---
name: nuc-media
description: Search for movies and TV shows to send directly to the local NUC for Real-Debrid downloading.
user-invocable: true
---

# NUC Media Agent

This skill grants the ability to search for media (movies and TV shows) across torrent indexers and send selected magnet links to a local NUC.

## Workflows

**Step 1: Search & Present**
When a user requests to download or find a movie:
1. Run the search script using the exact command below:
      python {baseDir}/nuc_media.py --action search --query "MOVIE_TITLE"

2. Read the terminal output and present the top 3 options to the user cleanly (Include Quality and File Size).

3. Do NOT show the raw magnet link to the user.

4. Ask the user: "Which option would you like me to send to the NUC?"

**Step 2: Execute & Confirm**
Once the user selects an option:

1. Extract the corresponding magnet link from your previous search results.

2. Run the download script using the exact command below:
    python {baseDir}/nuc_media.py --action download --magnet "MAGNET_LINK"

3. Inform the user that the command was successfully sent to the NUC and that the Telegram bot will handle the rest.
