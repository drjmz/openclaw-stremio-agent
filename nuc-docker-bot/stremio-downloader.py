import requests
import time
import os
import logging
import re
import json
import asyncio
import subprocess
import threading
from flask import Flask, request, jsonify
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes, JobQueue
from collections import deque

# --- CONFIGURATION ---
load_dotenv()
SCRIPT_VERSION = "v5.8.0 (OpenClaw Agent API)"

RD_API_KEY = os.getenv("RD_API_KEY")
DOWNLOAD_FOLDER = os.getenv("DOWNLOAD_FOLDER")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
AGENT_API_PORT = 5001

MAX_DOWNLOAD_RETRIES = 3
RETRY_DELAY_SECONDS = 10
LIST_ITEMS_PER_PAGE = 5
QUEUE_FILE = "queue.json"

if not all([RD_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, DOWNLOAD_FOLDER]):
    raise ValueError("One or more required environment variables are missing from .env file.")
# -------------------

RD_API_HOST = "https://api.real-debrid.com/rest/1.0"

# --- Logging Setup ---
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
logging.getLogger('werkzeug').setLevel(logging.ERROR) # Mute Flask access logs
logger = logging.getLogger(__name__)

# --- Global Async Context for Flask ---
bot_loop = None
bot_application = None

# --- Flask Agent API Setup ---
app = Flask(__name__)

@app.route('/api/download', methods=['POST'])
def api_download():
    data = request.json
    if not data or 'magnet' not in data:
        return jsonify({"error": "Missing 'magnet' in JSON payload"}), 400

    magnet = data['magnet']

    if bot_loop and bot_application:
        # Schedule the async RD workflow in the bot's main event loop
        asyncio.run_coroutine_threadsafe(
            process_magnet_from_agent(bot_application, magnet),
            bot_loop
        )
        return jsonify({"status": "processing", "message": "Magnet received and processing started."}), 200
    else:
        return jsonify({"error": "Bot event loop not ready"}), 500

def start_flask_api():
    logger.info(f"🎧 OpenClaw Listener API starting on port {AGENT_API_PORT}...")
    app.run(host='0.0.0.0', port=AGENT_API_PORT)

# --- Agent Processing Logic ---
async def process_magnet_from_agent(application: Application, magnet: str):
    await application.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text="🤖 *Agent Command Received*:\nSending magnet link to Real-Debrid...", parse_mode='Markdown')
    headers = {"Authorization": f"Bearer {RD_API_KEY}"}
    data = {"magnet": magnet}

    try:
        # 1. Add Magnet to RD
        res = await asyncio.to_thread(requests.post, f"{RD_API_HOST}/torrents/addMagnet", headers=headers, data=data, timeout=10)
        res.raise_for_status()
        torrent_id = res.json().get('id')

        # 2. Wait for RD to convert magnet to files
        info = None
        for _ in range(5):
            await asyncio.sleep(2)
            info_res = await asyncio.to_thread(requests.get, f"{RD_API_HOST}/torrents/info/{torrent_id}", headers=headers, timeout=10)
            info = info_res.json()
            if info['status'] != 'magnet_conversion':
                break

        # 3. Select Files (Auto-pick videos so it's ready for the monitor)
        if info['status'] == 'waiting_files_selection':
            file_ids = [str(f['id']) for f in info['files'] if f['path'].lower().endswith(('.mkv', '.mp4', '.avi'))]
            if not file_ids: 
                file_ids = [str(f['id']) for f in info['files']]
            
            sel_data = {"files": ",".join(file_ids)}
            await asyncio.to_thread(requests.post, f"{RD_API_HOST}/torrents/selectFiles/{torrent_id}", headers=headers, data=sel_data, timeout=10)

        # 4. Hand off to the standard Telegram Monitor
        # We purposely DO NOT auto-queue. The background monitor will find it in ~15 seconds.
        await application.bot.send_message(
            chat_id=TELEGRAM_CHAT_ID, 
            text=f"🤖 Link successfully prepped in Real-Debrid!\n*Waiting for the standard monitor to pop up with your Yes/No buttons...*", 
            parse_mode='Markdown'
        )

    except Exception as e:
        logger.error(f"Agent API Error: {e}")
        await application.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"❌ Agent request failed: {e}")

# --- Helper Functions ---
def get_rd_torrents(limit=25):
    headers = {"Authorization": f"Bearer {RD_API_KEY}"}
    try:
        response = requests.get(f"{RD_API_HOST}/torrents?limit={limit}", headers=headers, timeout=10)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error fetching RD torrents: {e}")
        return None

def get_rd_torrent_info(torrent_id):
    headers = {"Authorization": f"Bearer {RD_API_KEY}"}
    try:
        response = requests.get(f"{RD_API_HOST}/torrents/info/{torrent_id}", headers=headers, timeout=10)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error fetching torrent info for {torrent_id}: {e}")
        return None

def unrestrict_rd_link(link):
    headers = {"Authorization": f"Bearer {RD_API_KEY}"}
    data = {"link": link}
    try:
        response = requests.post(f"{RD_API_HOST}/unrestrict/link", headers=headers, data=data, timeout=10)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Error unrestricting link: {e}")
        return None

def parse_filename(filename):
    filename_clean = filename.replace('.', ' ')
    
    tv_match = re.search(r'^(.*?)[. _-]([Ss]([0-9]+)[Eex]([0-9]+)|[Ss]([0-9]+))', filename_clean, re.IGNORECASE)
    if tv_match:
        show_name = re.sub(r'[\._]', ' ', tv_match.group(1)).strip().title()
        show_name = re.sub(r'\b(19|20)\d{2}\b', '', show_name).strip()
        if tv_match.group(3) and tv_match.group(4):
            return {'type': 'tv', 'show': show_name, 'season': int(tv_match.group(3)), 'episode': int(tv_match.group(4))}
        elif tv_match.group(5):
            return {'type': 'tv', 'show': show_name, 'season': int(tv_match.group(5)), 'episode': 0}
    
    movie_match = re.search(r'^(.*?)[. _\(\[]([12][90][0-9]{2})[._\)\ ]', filename_clean)
    if movie_match:
        movie_title = movie_match.group(1).strip().title()
        movie_title = re.sub(r'[\._]', ' ', movie_title).strip()
        year = movie_match.group(2)
        return {'type': 'movie', 'title': movie_title, 'year': year, 'episode': 0}
        
    return None

def get_download_path_and_filename(base_folder, original_filename):
    extension = os.path.splitext(original_filename)[1]
    info = parse_filename(original_filename)
    
    if info:
        if info['type'] == 'tv':
            target_folder = os.path.join(base_folder, "TV Shows", info['show'], f"Season {info['season']:02d}")
            clean_name = f"{info['show']} - S{info['season']:02d}E{info['episode']:02d}{extension}"
            return target_folder, clean_name
            
        elif info['type'] == 'movie':
            folder_name = f"{info['title']} ({info['year']})"
            target_folder = os.path.join(base_folder, "Movies", folder_name)
            clean_name = f"{folder_name}{extension}"
            return target_folder, clean_name
    
    return os.path.join(base_folder, "Unsorted"), original_filename

# --- Download & Queue Logic ---
def save_queue_to_disk(context: ContextTypes.DEFAULT_TYPE):
    with open(QUEUE_FILE, 'w') as f:
        json.dump(list(context.bot_data['download_queue']), f)

def load_queue_from_disk(application: Application):
    if os.path.exists(QUEUE_FILE):
        with open(QUEUE_FILE, 'r') as f:
            try:
                queue_list = json.load(f)
                application.bot_data['download_queue'] = deque(queue_list)
                logger.info(f"Loaded {len(queue_list)} items from {QUEUE_FILE}")
            except json.JSONDecodeError:
                logger.warning(f"{QUEUE_FILE} is corrupted. Starting empty.")

def _blocking_wget_download(url, filepath):
    try:
        command = ['wget', url, '-O', filepath, '-c', '-T', '60']
        subprocess.run(command, check=True, capture_output=True, text=True)
        return "success"
    except subprocess.CalledProcessError as e:
        return f"Wget failed. Error: {e.stderr}"
    except Exception as e:
        return f"Unexpected Error: {e}"

async def download_file(context: ContextTypes.DEFAULT_TYPE, url, folder, filename, expected_size):
    target_folder, clean_filename = get_download_path_and_filename(folder, filename)
    filepath = os.path.join(target_folder, clean_filename)
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    if os.path.exists(filepath) and os.path.getsize(filepath) == expected_size:
        await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"☑️ Verified file already exists: `{clean_filename}`", parse_mode='Markdown')
        return True

    keyboard = [[InlineKeyboardButton("👁️ Watch Progress", callback_data='watch_progress_yes'), InlineKeyboardButton("Dismiss", callback_data='watch_progress_no')]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    progress_message = await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"⏳ Starting download: `{clean_filename}`", reply_markup=reply_markup, parse_mode='Markdown')

    context.bot_data['active_download'] = {'filepath': filepath, 'filename': clean_filename, 'total_size': expected_size, 'message_id': progress_message.message_id, 'watch_enabled': False}

    for attempt in range(MAX_DOWNLOAD_RETRIES):
        result = await asyncio.to_thread(_blocking_wget_download, url, filepath)
        if result == "success":
            local_file_size = os.path.getsize(filepath)
            if local_file_size == expected_size:
                await context.bot.edit_message_text(chat_id=TELEGRAM_CHAT_ID, message_id=progress_message.message_id, text=f"✅ Download complete and verified: `{clean_filename}`", parse_mode='Markdown')
                return True
            else:
                os.remove(filepath)
                error_message = f"❌ Verification FAILED for `{clean_filename}`."
                if attempt < MAX_DOWNLOAD_RETRIES - 1:
                    await context.bot.edit_message_text(chat_id=TELEGRAM_CHAT_ID, message_id=progress_message.message_id, text=f"{error_message} Retrying...", parse_mode='Markdown')
                    await asyncio.sleep(RETRY_DELAY_SECONDS)
                else:
                    await context.bot.edit_message_text(chat_id=TELEGRAM_CHAT_ID, message_id=progress_message.message_id, text=error_message, parse_mode='Markdown')
        else:
            if attempt < MAX_DOWNLOAD_RETRIES - 1:
                await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"⚠️ Attempt {attempt + 1} failed. Retrying...\nError: `{result}`", parse_mode='Markdown')
                await asyncio.sleep(RETRY_DELAY_SECONDS)
            else:
                await context.bot.edit_message_text(chat_id=TELEGRAM_CHAT_ID, message_id=progress_message.message_id, text=f"❌ Download FAILED for `{clean_filename}`.\nError: `{result}`", parse_mode='Markdown')
                return False
    return False

async def process_download_queue(context: ContextTypes.DEFAULT_TYPE):
    is_downloading = context.bot_data.get('is_downloading', False)
    queue_size = len(context.bot_data.get('download_queue', deque()))

    if is_downloading or queue_size == 0:
        return

    context.bot_data['is_downloading'] = True
    try:
        job_info = context.bot_data['download_queue'].popleft()
        save_queue_to_disk(context)
        logger.info(f"Popped '{job_info.get('filename')}' from queue. Starting download process.")
        await download_file(context, **job_info)
    except Exception as e:
        logger.error(f"An unexpected error occurred in process_download_queue: {e}", exc_info=True)
    finally:
        logger.info("Download process finished. Resetting flags.")
        context.bot_data['active_download'] = None
        context.bot_data['is_downloading'] = False

async def add_to_download_queue(context: ContextTypes.DEFAULT_TYPE, job_info):
    context.bot_data['download_queue'].append(job_info)
    save_queue_to_disk(context)
    await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"➕ Added to queue: `{job_info['filename'].lstrip('/')}`", parse_mode='Markdown')

async def update_progress_message(context: ContextTypes.DEFAULT_TYPE):
    active_download = context.bot_data.get('active_download')
    if not active_download or not active_download.get('watch_enabled'): return
    filepath, total_size, message_id, filename = active_download.get('filepath'), active_download.get('total_size'), active_download.get('message_id'), active_download.get('filename')
    try:
        if os.path.exists(filepath):
            current_size = os.path.getsize(filepath)
            if total_size > 0:
                percent = (current_size / total_size) * 100
                progress_text = f"Downloading `{filename}`... {percent:.1f}%"
                if progress_text != context.bot_data.get('last_progress_text'):
                    await context.bot.edit_message_text(chat_id=TELEGRAM_CHAT_ID, message_id=message_id, text=progress_text, parse_mode='Markdown')
                    context.bot_data['last_progress_text'] = progress_text
    except BadRequest as e:
        if "Message is not modified" in str(e): pass
        else: logger.error(f"Error updating progress message: {e}")
    except Exception as e: logger.error(f"Error checking file progress: {e}")

# --- Monitor & Pack Logic ---
async def process_new_torrents(context: ContextTypes.DEFAULT_TYPE):
    new_torrents = context.job.data
    for torrent in new_torrents:
        logger.info(f"Processing new torrent: {torrent['filename']}")
        torrent_info = get_rd_torrent_info(torrent['id'])
        if not torrent_info or not torrent_info['files']:
            logger.warning(f"Could not get info for torrent {torrent['id']}")
            continue

        is_pack = len(torrent_info['files']) > 1 and any(parse_filename(f['path']) for f in torrent_info['files'])
        if is_pack:
            context.bot_data['last_pack'] = torrent_info
            episodes = sorted([f for f in torrent_info['files'] if parse_filename(f['path'])], key=lambda x: parse_filename(x['path']).get('episode', 0))
            pack_name = torrent_info['filename']
            link_map = {i: link for i, link in enumerate(torrent_info['links'])}
            keyboard = [[InlineKeyboardButton("⬇️ Download All Episodes", callback_data='pack_dl_all')]]
            for file_index, file in enumerate(torrent_info['files']):
                ep_info = parse_filename(file['path'])
                if ep_info and ep_info.get('type') == 'tv':
                    button_text = f"⬇️ Just S{ep_info['season']:02d}E{ep_info['episode']:02d}"
                    context.bot_data[f"single_item_{file['id']}"] = {'id': file['id'], 'filename': file['path'], 'link': link_map.get(file_index)}
                    keyboard.append([InlineKeyboardButton(button_text, callback_data=f"single_dl_yes_{file['id']}")])
            keyboard.append([InlineKeyboardButton("❌ Ignore Pack", callback_data='pack_ignore')])
            reply_markup = InlineKeyboardMarkup(keyboard)
            await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"✨ New TV Pack Detected: `{pack_name}`\n({len(episodes)} episodes found)", reply_markup=reply_markup, parse_mode='Markdown')
        else:
            file = torrent_info['files'][0]
            link = torrent_info['links'][0] if torrent_info['links'] else None
            logger.info(f"Storing single item {file['path']} with link: {link}")
            context.bot_data[f"single_item_{file['id']}"] = {'id': file['id'], 'filename': file['path'], 'link': link}
            keyboard = [[InlineKeyboardButton("✅ Yes", callback_data=f"single_dl_yes_{file['id']}")], [InlineKeyboardButton("❌ No", callback_data=f"single_dl_no_{file['id']}")]]
            reply_markup = InlineKeyboardMarkup(keyboard)
            await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"✨ New Item Detected:\n\n`{file['path']}`\n\nDownload this file?", reply_markup=reply_markup, parse_mode='Markdown')

async def monitor_rd(context: ContextTypes.DEFAULT_TYPE):
    logger.info("Checking Real-Debrid for new torrents...")
    torrents = get_rd_torrents(limit=10)
    if not torrents: return

    processed_ids = context.bot_data.get('processed_ids', set())
    new_torrents = [t for t in torrents if t['id'] not in processed_ids]

    if not new_torrents:
        logger.info("No new torrents found.")
        return

    logger.info(f"Found {len(new_torrents)} new torrent(s).")
    for torrent in new_torrents:
        processed_ids.add(torrent['id'])
    context.bot_data['processed_ids'] = processed_ids

    context.job_queue.run_once(process_new_torrents, 10, data=new_torrents, name=f"process_{new_torrents[0]['id']}")

# --- Telegram Handlers ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"👋 Hello! Real-Debrid Bot here.\n\n*Version: {SCRIPT_VERSION}*\n\n/list, /monitor, /stop, /status, /queue, /watch, /unwatch", parse_mode='Markdown')

async def show_queue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    queue = context.bot_data.get('download_queue', deque())
    if not queue:
        await update.message.reply_text("The download queue is currently empty.")
        return
    message = "📥 **Download Queue:**\n"
    for i, job in enumerate(queue): message += f"{i+1}. `{job['filename'].lstrip('/')}`\n"
    await update.message.reply_text(message, parse_mode='Markdown')

async def list_torrents(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = await update.message.reply_text("⏳ Fetching recent torrents...")
    torrents = get_rd_torrents(limit=25)
    if not torrents:
        await message.edit_text("Could not fetch torrents or list is empty.")
        return
    context.user_data['list_torrents'] = torrents
    context.user_data['list_page'] = 0
    await send_paginated_list(message, context)

async def send_paginated_list(message: Update.message, context: ContextTypes.DEFAULT_TYPE):
    page, torrents = context.user_data.get('list_page', 0), context.user_data.get('list_torrents', [])
    start_index, end_index = page * LIST_ITEMS_PER_PAGE, (page + 1) * LIST_ITEMS_PER_PAGE
    page_items, keyboard = torrents[start_index:end_index], []
    for i, torrent in enumerate(page_items):
        item_index = start_index + i
        short_name = torrent['filename'][:40] + "..." if len(torrent['filename']) > 40 else torrent['filename']
        keyboard.append([InlineKeyboardButton(f"[{item_index+1}] {short_name}", callback_data=f"list_select_{item_index}")])
    nav_row = [InlineKeyboardButton("⬅️ Prev", callback_data="list_prev")] if page > 0 else []
    if end_index < len(torrents): nav_row.append(InlineKeyboardButton("Next ➡️", callback_data="list_next"))
    if nav_row: keyboard.append(nav_row)
    reply_markup = InlineKeyboardMarkup(keyboard)
    try:
        await message.edit_text(text=f"**Recent Real-Debrid Torrents (Page {page + 1})**", reply_markup=reply_markup, parse_mode='Markdown')
    except BadRequest as e:
        if "Message is not modified" in str(e): logger.info("Ignoring benign 'Message is not modified' error.")
        else: raise

async def start_monitoring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.job_queue.get_jobs_by_name("rd_monitor_job"):
        await update.message.reply_text("Already monitoring!")
        return
    context.job_queue.run_repeating(monitor_rd, interval=15, first=1, name="rd_monitor_job")
    await update.message.reply_text("✅ Monitoring has started.")

async def stop_monitoring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    job = context.job_queue.get_jobs_by_name("rd_monitor_job")
    if job:
        job[0].schedule_removal()
        await update.message.reply_text("🛑 Monitoring has stopped.")
    else:
        await update.message.reply_text("I wasn't monitoring anyway.")

async def check_monitoring_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    job = context.job_queue.get_jobs_by_name("rd_monitor_job")
    await update.message.reply_text(f"Monitoring status: {'ACTIVE' if job else 'INACTIVE'}")

async def watch_progress(update: Update, context: ContextTypes.DEFAULT_TYPE):
    active_download = context.bot_data.get('active_download')
    if not active_download:
        await update.message.reply_text("No active download to watch.")
        return
    active_download['watch_enabled'] = True
    await update.message.reply_text("👁️ Progress updates enabled for the current download.")

async def unwatch_progress(update: Update, context: ContextTypes.DEFAULT_TYPE):
    active_download = context.bot_data.get('active_download')
    if not active_download:
        await update.message.reply_text("No active download to unwatch.")
        return
    active_download['watch_enabled'] = False
    context.bot_data['last_progress_text'] = ""
    await update.message.reply_text("🤫 Progress updates disabled for the current download.")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    choice = query.data
    logger.info(f"Button pressed with data: '{choice}'")
    try:
        if choice.startswith("watch_progress_"):
            active_download = context.bot_data.get('active_download')
            if not active_download:
                await query.edit_message_text(text="This download has already completed or failed.")
                return
            if choice == 'watch_progress_yes': active_download['watch_enabled'] = True
            await query.edit_message_text(text=query.message.text, reply_markup=None)
            return

        if choice.startswith("list_"):
            if choice == "list_next" or choice == "list_prev":
                if choice == "list_next": context.user_data['list_page'] += 1
                else: context.user_data['list_page'] -= 1
                await send_paginated_list(query.message, context)
            elif choice.startswith("list_select_"):
                item_index = int(choice.split('_')[-1])
                selected_torrent = context.user_data['list_torrents'][item_index]
                await query.message.delete()
                context.job_queue.run_once(process_new_torrents, 0, data=[selected_torrent], name=f"process_{selected_torrent['id']}")
            return

        elif choice.startswith("single_dl_"):
            parts = choice.split('_'); action = parts[2]; item_id = int(parts[3])
            item_to_download = context.bot_data.get(f"single_item_{item_id}")
            if not item_to_download:
                await query.edit_message_text(text="Sorry, request timed out.")
                return
            if action == 'yes':
                await query.edit_message_text(text=f"OK, checking link for:\n`{item_to_download['filename']}`", parse_mode='Markdown')
                link_to_unrestrict = item_to_download.get('link')
                if link_to_unrestrict:
                    unrestricted_link = unrestrict_rd_link(link_to_unrestrict)
                    if unrestricted_link and unrestricted_link.get('download'):
                        job_info = {'url': unrestricted_link['download'], 'folder': DOWNLOAD_FOLDER, 'filename': unrestricted_link['filename'], 'expected_size': unrestricted_link['filesize']}
                        await add_to_download_queue(context, job_info)
                    else:
                        await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"❌ Failed to get a valid download link.")
                else:
                    await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"❌ No link found for this item.")
            else:
                await query.edit_message_text(text="OK, download cancelled.")
            if f"single_item_{item_id}" in context.bot_data: del context.bot_data[f"single_item_{item_id}"]
            return

        elif choice.startswith("pack_"):
            pack_info = context.bot_data.get('last_pack')
            if not pack_info:
                await query.edit_message_text(text="Sorry, request timed out.")
                return
            if choice == 'pack_ignore':
                await query.edit_message_text(text="OK, I will ignore this pack.")
            elif choice == 'pack_dl_all':
                await query.edit_message_text(text=f"OK, adding files to the download queue...")
                items_to_process = pack_info.get('files', [])
                link_map = {i: link for i, link in enumerate(pack_info.get('links', []))}
                for file_index, item in enumerate(items_to_process):
                    link_to_unrestrict = link_map.get(file_index)
                    if link_to_unrestrict:
                        unrestricted_link = unrestrict_rd_link(link_to_unrestrict)
                        if unrestricted_link and unrestricted_link.get('download'):
                            job_info = {'url': unrestricted_link['download'], 'folder': DOWNLOAD_FOLDER, 'filename': unrestricted_link['filename'], 'expected_size': unrestricted_link['filesize']}
                            await add_to_download_queue(context, job_info)
                        else:
                            await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"❌ Could not get link for `{item.get('path')}`.", parse_mode='Markdown')
                    else:
                        await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text=f"❌ Link not found for `{item.get('path')}`.", parse_mode='Markdown')
            if 'last_pack' in context.bot_data: del context.bot_data['last_pack']

    except Exception as e:
        logger.error(f"An unexpected error occurred in button_callback: {e}", exc_info=True)
        await context.bot.send_message(chat_id=TELEGRAM_CHAT_ID, text="An unexpected error occurred. Please check the logs.")

async def post_init(application: Application):
    global bot_loop, bot_application
    bot_loop = asyncio.get_running_loop()
    bot_application = application

    # Start Flask API inside a daemon thread
    threading.Thread(target=start_flask_api, daemon=True).start()

    logger.info("Priming script with existing Real-Debrid history...")
    initial_torrents = get_rd_torrents()
    if initial_torrents:
        application.bot_data['processed_ids'] = {t['id'] for t in initial_torrents}
    else:
        application.bot_data['processed_ids'] = set()
    logger.info(f"Primed with {len(application.bot_data['processed_ids'])} existing torrent(s). Bot is ready.")

    application.bot_data['download_queue'] = deque()
    application.bot_data['is_downloading'] = False
    application.bot_data['active_download'] = None
    application.bot_data['last_progress_text'] = ""
    load_queue_from_disk(application)

    application.job_queue.run_repeating(process_download_queue, interval=5, first=1, name="download_queue_processor")
    application.job_queue.run_repeating(update_progress_message, interval=8, name="progress_updater")
    application.job_queue.run_repeating(monitor_rd, interval=15, first=5, name="rd_monitor_job")

def main():
    if not os.path.isdir(DOWNLOAD_FOLDER):
        os.makedirs(DOWNLOAD_FOLDER, exist_ok=True)
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("list", list_torrents))
    application.add_handler(CommandHandler("monitor", start_monitoring))
    application.add_handler(CommandHandler("stop", stop_monitoring))
    application.add_handler(CommandHandler("status", check_monitoring_status))
    application.add_handler(CommandHandler("queue", show_queue))
    application.add_handler(CommandHandler("watch", watch_progress))
    application.add_handler(CommandHandler("unwatch", unwatch_progress))
    application.add_handler(CallbackQueryHandler(button_callback))
    logger.info(f"🚀 {SCRIPT_VERSION} is running...")
    application.run_polling()

if __name__ == "__main__":
    main()
