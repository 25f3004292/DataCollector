# Usage rules (the rulebook)

Research Collector is a tool. It helps you find and download open research papers and free university course
materials for **your own study and non-commercial research**. The documents it downloads are **not ours and not
yours**: they belong to their authors and publishers, and each one keeps its own licence. By using the app you
agree to follow these rules.

> This page is a plain-language summary, not legal advice. Licences and the law where you live decide what is
> allowed. If you plan to publish a dataset or a trained model, or to make money, get proper legal advice first.

## In one minute

| You may | You may not |
|---|---|
| Read, study and take notes on everything you collect | Sell, or charge for, anything made from the collected material |
| Use it for non-commercial research and learning | Re-upload or share PDFs whose licence doesn't allow it (most papers) |
| Ask an AI questions about it (with the limits below) | Remove authors' names or claim their work as yours |
| Train a **non-commercial** model on **openly licensed** material | Train on "unknown licence" or **NoDerivatives (ND)** documents and share the result |
| Share your own notes and summaries, citing the sources | Use the app to get around paywalls, logins or bot protection |

## 1. Every document keeps its own licence

The app records the licence each source reports (see **Library → Catalog**, or `infocollector licenses`).

| Licence | What it means for you |
|---|---|
| **CC0 / public domain** | Free to use for anything. |
| **CC BY** | Any use, including commercial, if you credit the authors. |
| **CC BY-SA** | Like CC BY; things you make from it and share must use the same licence. |
| **CC BY-NC** | Non-commercial use only, with credit. |
| **CC BY-NC-SA** (MIT OCW, Stanford SEE) | Non-commercial only, with credit; what you share must be CC BY-NC-SA too. |
| **CC BY-NC-ND** | Non-commercial only, and **no modified versions may be shared** (a trained model may count as one). |
| **Unknown / not stated** (many papers, NPTEL, arXiv's default licence) | Treat as **all rights reserved**: personal study and research only. Don't share or train on it. |

**arXiv:** its default licence gives readers no reuse rights. arXiv's terms allow you to store and use papers
**for personal use or research**, but not to redistribute or host the PDFs.

**MIT OpenCourseWare** (CC BY-NC-SA 4.0) explicitly allows training AI models on its content when you credit
MIT OCW, use the model only non-commercially, and share any model you derive under CC BY-NC-SA 4.0 (or a
compatible licence).

## 2. "Non-commercial" means

No selling, no paid courses or subscriptions built on the material, no ads around it, and no use inside a business
product. What counts is **how the material is used**, not who you are: a student selling notes built on CC BY-NC
content is still commercial use.

## 3. Using an AI with your library

The app sends parts of documents (short excerpts and abstracts) to the AI model you configure, to answer and teach.

* **Gemini free tier:** Google's terms say it **uses what you send to improve its products, and human reviewers
  may read it**. Sending NC or all-rights-reserved text there may go beyond what those licences allow. So by
  default the app sends **full text only from openly licensed documents (CC0, CC BY, CC BY-SA)**, and just titles
  and short abstracts for everything else. You can change this in **Settings → AI & licences** if you use a paid
  key (Google doesn't train on paid-tier prompts).
* Never send sensitive or personal information to a free-tier AI.
* Google requires Gemini API users to be **18 or older**.

## 4. Training your own model

* Build the training set with `infocollector build-corpus out/` (default: `--licenses noncommercial-training`). It
  keeps CC0, public domain, CC BY, CC BY-SA, CC BY-NC and CC BY-NC-SA, and **drops ND and unknown-licence
  documents**. It also writes `ATTRIBUTION.md` listing every source.
* A model trained on NC or SA material is **non-commercial**. If you share it, use a compatible licence (for OCW
  and Stanford SEE material: CC BY-NC-SA 4.0) and include the attribution file.
* Training is only as safe as your filter: check `infocollector licenses` first.

## 5. Sharing

* **Share freely:** the app's source code (MIT licence), your own notes and summaries, and links to papers and courses.
* **Share only if the licence allows:** PDFs and course files (CC licences allow non-commercial sharing with
  credit; ND allows unmodified copies only).
* **Never share:** documents with unknown or all-rights-reserved licences, your `data` folder, or your API keys.

## 6. How the app behaves

It uses official APIs where they exist, follows each site's `robots.txt` and crawl delays (arXiv asks for 15
seconds between requests), skips paywalled and Google Drive links, never gets around bot protection, and only
downloads open-access copies. Please don't modify it to do otherwise.

## 7. Your responsibility

You decide how you use what you collect. If a rights holder asks you to delete something, delete it
(**Library → Documents → Delete**). This project's authors don't host, distribute or vouch for any downloaded
content and accept no liability for how it's used (see `LICENSE`).
