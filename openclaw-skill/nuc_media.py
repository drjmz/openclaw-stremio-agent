import sys
import argparse
import requests
import urllib.parse

# Hardcoded NUC IP based on your setup
NUC_URL = "http://YOUR_NUC_IP_HERE:5001/api/download"

def search_movie(query: str):
    """Searches Cinemeta and Torrentio and prints the results."""
    
    # The fake mustache: Pretend to be a normal Windows Chrome browser
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
        'Accept': 'application/json'
    }

    meta_url = f"https://v3-cinemeta.strem.io/catalog/movie/top/search={urllib.parse.quote(query)}.json"
    try:
        # Pass the headers into the request
        meta_res = requests.get(meta_url, headers=headers).json()
        if not meta_res.get('metas'):
            print(f"Sorry, I couldn't find any movies matching '{query}'.")
            return
        
        best_match = meta_res['metas'][0]
        imdb_id = best_match.get('imdb_id')
        title = best_match.get('name')
        year = best_match.get('year')
        
    except Exception as e:
        print(f"Error searching for movie metadata: {e}")
        return

    torrentio_url = f"https://torrentio.strem.fun/stream/movie/{imdb_id}.json"
    try:
        # Pass the headers into the Torrentio request too
        stream_res = requests.get(torrentio_url, headers=headers).json()
        if not stream_res.get('streams'):
            print(f"I found {title} ({year}), but there are no streams available right now.")
            return

        streams = stream_res['streams']
        print(f"Found results for: {title} ({year})\n")
        
        for i, stream in enumerate(streams[:5]):
            quality = stream.get('name', 'Unknown Quality')
            details = stream.get('title', '').split('\n')
            size = details[1] if len(details) > 1 else "Unknown Size"
            
            info_hash = stream.get('infoHash')
            if info_hash:
                magnet = f"magnet:?xt=urn:btih:{info_hash}&dn={urllib.parse.quote(title)}"
                print(f"Option {i+1}: {quality} | {size}")
                print(f"Magnet: {magnet}\n")
                
    except Exception as e:
        print(f"Error scraping streams: {e}")
def download_to_nuc(magnet_link: str):
    """Sends the magnet link to the NUC API."""
    try:
        payload = {"magnet": magnet_link}
        response = requests.post(NUC_URL, json=payload, timeout=5)
        if response.status_code == 200:
            print("Successfully sent to the NUC! The bot is processing it via Real-Debrid.")
        else:
            print(f"Failed to send to NUC. Status Code: {response.status_code}")
    except Exception as e:
        print(f"Error connecting to the NUC API: {e}")

if __name__ == "__main__":
    # Setup Argument Parser so OpenClaw can talk to this script via Terminal
    parser = argparse.ArgumentParser(description="NUC Media Agent CLI Tool")
    parser.add_argument('--action', type=str, required=True, choices=['search', 'download'], help="Action to perform")
    parser.add_argument('--query', type=str, help="Movie title to search for (required if action is search)")
    parser.add_argument('--magnet', type=str, help="Magnet link to download (required if action is download)")

    args = parser.parse_args()

    # Route the command to the right function
    if args.action == 'search':
        if not args.query:
            print("Error: --query is required for search action.")
            sys.exit(1)
        search_movie(args.query)
        
    elif args.action == 'download':
        if not args.magnet:
            print("Error: --magnet is required for download action.")
            sys.exit(1)
        download_to_nuc(args.magnet)
