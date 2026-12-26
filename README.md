# Instagram video uploader

This command-line tool uploads supported videos in a folder through Instagram's
desktop Create > Post flow. Instagram publishes uploaded videos as Reels.
It uses a visible Chromium browser, so no Instagram API key or password is
stored by the script. On the first run, log in manually in the browser; the
browser profile is kept in your home folder for later runs.

## Setup

Install Python 3.10 or newer, then run these commands from this folder:

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## Use

Preview the videos that would be uploaded:

```powershell
python .\instagram_uploader.py "C:\Users\you\Videos\to-upload" --dry-run
```

Upload new videos:

```powershell
python .\instagram_uploader.py "C:\Users\you\Videos\to-upload"
```

Limit a run to one new video:

```powershell
python .\instagram_uploader.py "C:\Users\you\Videos\to-upload" --max-uploads 1
```

Only `.mp4`, `.mov`, and `.m4v` files directly inside the folder are processed.
The caption is derived from each filename. Leading sequence numbers and
timestamps (such as `001_0h02m31s_s7_`) are removed; underscores and hyphens in
the remaining title become spaces. Upload history and the signed-in browser
profile are stored in `%USERPROFILE%\.insta-video-uploader`.

The tool skips exact video content already recorded as successfully uploaded,
even if the file is renamed. This history is local to this computer and does
not inspect Reels published before the tool was used or from another device.
After sharing, the script waits for Instagram's success confirmation without a
fixed timeout, so slow uploads do not cause the browser to close automatically.
It selects the 9:16 crop ratio on the Reel crop screen, prints a waiting notice
every minute, and closes Instagram's “Shared reel” confirmation before starting
the next video. Each successful upload shows its progress (for example,
`UPLOADED [2/5]`), followed by a count of the new videos uploaded in that run.
If you interrupt a run, check Instagram before retrying: an upload may have
completed even if it was not added to local history. Instagram can change its
website, which may require updating the browser automation selectors.
