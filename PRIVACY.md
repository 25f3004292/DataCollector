# Privacy

Research Collector runs **entirely on your computer**. There is no account, no server of ours, no analytics and
no tracking.

## What stays on your computer

Everything in your data folder (`data\` by default): your chats, collected papers and their text, downloaded
documents, catalogue shelves, reading status and notes, your API keys, and the logs.

* API keys are stored in `data\keys.json` (or your `.env` file) in plain text, readable by anyone who can use your
  user account. Don't share that folder, and don't commit it to Git (`.gitignore` already excludes it).
* The local web server only listens on `127.0.0.1` and refuses requests from other websites.

## What leaves your computer, and to whom

| Sent to | What | Why |
|---|---|---|
| **Google (Gemini API)** or **Anthropic (Claude API)**: whichever key you add | Your chat messages; titles, abstracts and short excerpts of documents (full text only for openly licensed ones by default) | To plan searches, rank results and write answers and lessons |
| **Paper sources** (arXiv, OpenAlex, Semantic Scholar, Europe PMC, OpenReview and others) | Your search terms | To find papers |
| **Course sites** (MIT OCW and MIT Learn, Stanford SEE, NPTEL) and paper publishers | Search terms and download requests | To find and download documents |

Each of these services has its own privacy policy. In particular, **on the Gemini free tier Google uses what you
send to improve its products, and human reviewers may read it**: don't put personal or sensitive information in
your messages. Requests to websites identify the app by its User-Agent (`infocollector/...`), not by your name.

## Deleting your data

Delete chats, files and shelves in the app, or delete the whole data folder. Your keys are removed with
**Settings → API keys → Remove** (or by deleting `data\keys.json`).
