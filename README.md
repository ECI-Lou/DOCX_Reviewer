# AI Reviewer Portal

<div align="center">
  <h3 align="center">AI-powered DOCX translation review with Microsoft Word tracked changes</h3>
  <p align="center">
    Compare source and target Word documents, review translations with your preferred LLM provider, and download a revised target DOCX with Word-compatible change tracking.
    <br />
    <br />
    <a href="./README.md"><strong>English</strong></a>
    ·
    <a href="./README.zh-CN.md"><strong>简体中文</strong></a>
  </p>
</div>

## Table of Contents

- [About The Project](#about-the-project)
- [Built With](#built-with)
- [Getting Started](#getting-started)
- [Usage](#usage)
- [API Overview](#api-overview)
- [Architecture](#architecture)
- [Troubleshooting](#troubleshooting)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)
- [Acknowledgments](#acknowledgments)

## About The Project

AI Reviewer Portal is a local web application for translation review workflows. It takes a source `.docx` and a target `.docx`, sends review prompts to a selected model provider, and generates a revised target `.docx` with native Microsoft Word tracked changes.

This project is designed for a human-in-the-loop review flow:

- The AI reviews the translation against the source text
- The backend writes revisions directly into the target DOCX
- The reviewer opens the result in Microsoft Word
- Each change can be accepted or rejected individually

Current highlights:

- Multiple provider options: Local, Gemini, OpenRouter, DeepSeek
- Editable role and format prompts
- Browser-side saved settings for provider configuration and prompts
- Optional API key persistence on the current device
- Async jobs with progress, token usage, elapsed time, cancellation, and recent task history
- Active job recovery after page refresh
- Native DOCX tracked insertions and deletions
- Mixed diff granularity for more readable change markup
- Minimal paragraph alignment for simple split-paragraph cases

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Built With

- Python
- FastAPI
- Uvicorn
- Requests
- Tailwind CSS
- Native DOCX XML editing

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Getting Started

### Prerequisites

- Python 3.10 or newer recommended
- Windows recommended for the current local workflow
- Microsoft Word recommended for final tracked-change review

### Installation

1. Clone the repository.
2. Install dependencies:

```bash
python -m pip install -r requirements.txt
```

3. Start the backend from the project root:

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

4. Open the portal in your browser:

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

Notes:

- On Windows, running without `--reload` is usually more stable for manual testing.
- If you switch branches, restart the backend to ensure you are running the current branch's code.
- For LAN sharing, bind to `0.0.0.0` and open the chosen port in Windows Firewall, for example:

```bash
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Usage

1. Choose a provider in the left panel.
2. Configure the model, base URL, and API key if needed.
3. Edit the `Role Prompt` and `Format Prompt` if required.
4. The browser automatically restores your last non-secret settings. API keys are only saved if `Remember API keys on this device` is enabled.
4. Upload the source and target `.docx` files.
5. Click `Start Review`.
6. Wait for the job to finish and monitor:
   - progress
   - token usage
   - elapsed time
   - cancellation state
   - recent tasks
7. If needed, click `Cancel Review`. Cancellation is cooperative and takes effect after the current provider call finishes.
8. If the page is refreshed during an active job, the frontend restores the running job state and continues polling.
9. Download the revised target document.
10. Open it in Microsoft Word and accept or reject revisions.

Provider notes:

- Local / Ollama: use an Ollama generate endpoint such as `http://localhost:11434/api/generate`
- Local / Jan: use the Jan base URL, usually `http://127.0.0.1:1927`
- `Test Jan Connection` is shown only when `Local Model` + `Jan API Server` is selected
- DeepSeek: a base URL such as `https://api.deepseek.com/v1` is preferred
- OpenRouter: supports auto-selection or a custom model ID

Review behavior:

- Review is performed paragraph by paragraph
- A minimal alignment layer helps with `1:1` and `1:2` paragraph mapping
- Tracked changes are generated against the target document, not the source document

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## API Overview

### `GET /`

Serves the portal frontend.

### `GET /api/health`

Returns a simple health payload:

```json
{
  "status": "ok"
}
```

### `POST /api/review`

Creates an async review job.

Form fields:

- `source_file`
- `target_file`
- `provider`
- `model_id`
- `api_url`
- `api_key`
- `local_mode`
- `openrouter_mode`
- `role_prompt`
- `format_prompt`

### `GET /api/review/{job_id}`

Returns job status, progress, token usage, elapsed time, result metadata, cancellation state, and error details when applicable.

### `POST /api/review/{job_id}/cancel`

Requests cancellation for an active review job. Cancellation is cooperative: the backend stops after the current in-flight provider call completes.

### `GET /api/history`

Returns recent in-memory jobs for the UI history panel.

### `GET /api/download/{job_id}`

Downloads the revised target document after the job completes.

### `POST /api/debug/jan`

Runs endpoint diagnostics for Jan and returns a connectivity summary plus a suggestion string.

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Architecture

Main files:

- [`Portal.html`](./Portal.html): single-page frontend UI
- [`backend/main.py`](./backend/main.py): FastAPI routes and job lifecycle
- [`backend/providers.py`](./backend/providers.py): provider adapters and Jan debug logic
- [`backend/docx_review.py`](./backend/docx_review.py): DOCX extraction, alignment, review orchestration, and tracked changes

Processing flow:

1. Save uploaded source and target files under `runs/<job_id>/`
2. Extract paragraphs from both DOCX files
3. Build a minimal source-target alignment map
4. Send review requests to the selected provider
5. Collect revised target paragraphs
6. Diff the original target text against revised text
7. Write `<w:ins>` and `<w:del>` revisions into the DOCX package
8. Return a downloadable revised target file

Implementation notes:

- Output filename format is `<target_stem>_<YYYYMMDDHHMMSS>.docx`
- History is in-memory only and resets on server restart
- Generated files remain under `runs/` until manually removed
- Diff granularity is mixed for better readability in Word
- Frontend settings and prompts are stored in `localStorage`
- Active running job recovery after refresh is stored in `sessionStorage`
- Cancellation is cooperative rather than hard-kill to avoid partial provider/session corruption

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Troubleshooting

### Jan returns 502

This usually means Jan received the request but failed to proxy it to its internal model server.

Check:

- Jan base URL should usually be the server root, for example `http://127.0.0.1:1927`
- `GET /models` succeeding does not guarantee `POST /chat/completions` will work; Jan's internal model session may still be broken
- The built-in `Test Jan Connection` can distinguish host-header issues, auth issues, endpoint mismatch, and Jan internal 502 cases
- Use the built-in `Test Jan Connection` action in the portal

### Jan returns `Invalid host header`

This is a Jan Trusted Hosts issue, not an API key issue.

Check:

- Add the LAN IP or hostname used by the client, for example `192.168.17.188`, to Jan's `Trusted Hosts`
- Restart Jan API Server after changing `Trusted Hosts`

### DeepSeek or other OpenAI-compatible provider fails

Check:

- API key
- model ID
- base URL formatting
- whether the provider expects a root URL or `/v1`

### `127.0.0.1:8000` cannot be reached

Check:

- whether the backend is running
- whether stale `python` processes are still holding the port
- whether you restarted the server after switching branches

### Other devices on the LAN cannot reach the portal

Check:

- Start Uvicorn with `--host 0.0.0.0` or your LAN IP instead of `127.0.0.1`
- Allow the chosen port through Windows Firewall
- Confirm the client is using the machine's LAN IP, not `127.0.0.1`

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Roadmap

- Expand alignment beyond `1:1` and `1:2`
- Improve handling for non-body content such as tables and boilerplate
- Persist job history across restarts
- Add stronger review constraints for multi-paragraph units
- Add authentication and multi-user support

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Contributing

Contributions are welcome if they improve review quality, provider compatibility, DOCX fidelity, or developer ergonomics.

A practical contribution flow:

1. Fork the project
2. Create a feature branch
3. Make and test your changes
4. Open a pull request with a focused description

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## License

No license file is currently included in this repository. Add a license before publishing or distributing the project externally.

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>

## Acknowledgments

- [Best README Template](https://github.com/othneildrew/Best-README-Template)
- Microsoft Word OpenXML revision model
- Ollama
- Jan
- Google Gemini
- OpenRouter
- DeepSeek

<p align="right">(<a href="#ai-reviewer-portal">back to top</a>)</p>
