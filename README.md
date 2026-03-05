# AI Reviewer Portal

This project provides a web portal and backend service for AI-based translation review.

## Features

- Upload source and target `.docx` files
- Choose model provider:
  - Local model (`Ollama` or `Jan` API server)
  - Google Gemini (`Flash` or `Pro`)
  - OpenRouter (`Auto Best` or custom Model ID)
  - DeepSeek (`deepseek-chat` or `deepseek-reasoner`)
- Customize role and format prompts
- Generate revised target `.docx` with Word-compatible tracked changes (`insertions/deletions`)
- Download revised document and accept/reject each revision in Microsoft Word
- Display token usage and review status in UI

## Run

1. Install dependencies:

```bash
python -m pip install -r requirements.txt
```

2. Start backend server:

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

3. Open portal:

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

## API

- `POST /api/review`
  - multipart form fields:
    - `source_file` (`.docx`)
    - `target_file` (`.docx`)
    - `provider` (`local` | `gemini` | `openrouter` | `deepseek`)
    - `model_id`
    - `api_url`
    - `api_key`
    - `local_mode` (`ollama` | `jan`)
    - `openrouter_mode` (`auto` | `custom`)
    - `role_prompt`
    - `format_prompt`

- `GET /api/download/{job_id}`
  - download revised document

- `POST /api/debug/jan`
  - form fields:
    - `api_url`
    - `api_key`
    - `model_id`
    - `timeout_seconds` (optional, default 20)
  - returns endpoint-level debug results and diagnosis suggestion
## Notes

- The current review strategy is paragraph-by-paragraph to keep revision mapping stable.
- Output files are stored in `runs/<job_id>/`.
- If provider responses do not include usage fields, token count is estimated.