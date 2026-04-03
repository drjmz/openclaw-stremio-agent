# 🎬 OpenClaw Stremio Agent

Turn your local AI into an **Agentic Media Butler**. 

This repository bridges an autonomous **OpenClaw** AI agent with a local, Dockerized Telegram bot. It allows you to use natural language (e.g., *"Download the 4K version of Dune 2"*) to search indexers, bypass Cloudflare, and send magnet links directly to your local server for processing via Real-Debrid.

## 🏗️ Architecture

This project is split into two halves: The **Brain** and the **Muscle**.

1. **The Brain (`openclaw-skill`):** A custom OpenClaw skill that searches Cinemeta and Torrentio. It uses a disguised `User-Agent` header to bypass Cloudflare's strict 403 blocks against automated scrapers.
2. **The Muscle (`nuc-docker-bot`):** A Python-based Telegram bot running in Docker. It features a background Flask API listener (Port 5001) that catches the magnet links sent by OpenClaw, adds them to Real-Debrid, and triggers a Telegram message asking for your final `[✅ Yes / ❌ No]` approval before downloading to your local drive.

---

## 🚀 Setup Guide

### Part 1: The Muscle (Your Media Server)
*Requires Docker and a Real-Debrid account.*

1. Copy the `nuc-docker-bot` folder to your server.
2. Rename `.env.example` to `.env` and fill in your Real-Debrid API key and Telegram credentials.
3. Start the bot:
      docker compose up -d --build
Note: Ensure your server's firewall allows internal network traffic on port 5001.

Part 2: The Brain (OpenClaw Agent)
Requires a running instance of OpenClaw (v2026).

Copy the openclaw-skill folder into your OpenClaw workspace (e.g., ~/.openclaw/workspace/skills/nuc_media/).

Open nuc_media.py and replace YOUR_NUC_IP_HERE with the actual local IP address of the server running your Docker bot.

Update your OpenClaw Gateway configuration (openclaw.json) to include the new skill directory in the extraDirs array.

Restart your OpenClaw Gateway.

🗣️ Usage Example
You: "Find me the new Batman movie."

OpenClaw: "I found The Batman (2022). Here are the top cached options:
1. 4K HDR | 24.1 GB
2. 1080p | 4.5 GB
Which one should I send to your server?"

You: "Option 1."

OpenClaw: "Done! The 24.1 GB 4K version has been sent to your server API."

(Seconds later, your Telegram Bot will notify you that the file is ready in Real-Debrid and ask if you want to pull it to your local hard drive).

⚠️ Disclaimer
This project is for educational and automation purposes only. Users are responsible for ensuring their media downloads comply with local laws and terms of service.
