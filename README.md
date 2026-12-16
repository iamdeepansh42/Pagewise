# Pagewise

Pagewise is a full-stack study assistant for documents, spreadsheets, slides and images. It saves conversations per account, processes uploads in the background, streams grounded answers with page citations, and renders multiple-choice quizzes. The API uses FastAPI, PostgreSQL with pgvector, and Google's Gemini Developer API when configured.

## Run locally

1. Install Docker Desktop and start Docker.
2. Copy `.env.example` to `.env` and set a long random `JWT_SECRET`. Set `GEMINI_API_KEY` from Google AI Studio to enable Gemini answers, summaries, quizzes, and semantic retrieval. Pagewise uses the Gemini free-tier models by default and does not configure paid billing. Without a key, Pagewise uses local lexical search and fallback responses.
3. Start the stack:

   ```sh
   docker compose up --build
   ```

4. Open [http://localhost:3000](http://localhost:3000). The API health endpoint is [http://localhost:8000/health](http://localhost:8000/health).

## Uploading notes

Select one or more files, up to **1 GB (1,073,741,824 bytes) each**. The browser uploads files one at a time and displays progress and a cancel button. If a transfer is interrupted, select the file again.

A green library status means the indexed text can be used for chat, summaries and quizzes. The library shows progress while Pagewise reads additional visuals and prepares semantic search. For a summary covering all available figures, wait until visual processing finishes. Image-only scans need OCR or visual analysis before the first text becomes available.

| Source | How citations work |
| --- | --- |
| PDF, DOC, DOCX, PPT, PPTX | PDF page or rendered Office page or slide |
| XLS, XLSX, CSV | Sequential row groups with sheet names, row numbers and column labels. Excel uses saved cell values. Rendered workbook figures follow the row groups. |
| TXT, MD, Markdown | Text blocks and Markdown sections, encoded in UTF-8 or BOM-marked UTF-16 |
| PNG, JPG, JPEG, WEBP, BMP, GIF, TIFF, TIF | First frame or individual TIFF pages |

The Docker API image includes LibreOffice for conversion and Tesseract for English and Hindi OCR. With a Gemini key, rendered visual pages and images are sent to Gemini during indexing. Descriptions of figures, charts and tables are stored alongside source text for search, chat, summaries and quizzes. Without a key or if visual analysis fails, only native text and readable OCR are available. Check library warnings and verify important numbers against the source. Re-upload older documents to index visuals.

Leave space for the original upload, temporary conversions and the database index. The browser streams directly to disk. Office conversion can require additional memory and has a ten-minute timeout. Office archives may expand to 4 GiB and images may contain up to 80 megapixels per frame. Large visual documents can take time and consume model quota. If using a reverse proxy, allow the upload size and adequate request time.

Summaries combine bounded AI requests into a topic-wise summary. Above 240 indexed chunks for summaries or 80 for quizzes, Pagewise samples across the library and displays a notice. If `GEMINI_API_KEY` is blank or a model request fails, Pagewise returns a clearly labeled local extractive summary. Put a valid key in the root `.env` and recreate the API container. The default text model is `gemini-3.1-flash-lite`. Gemini calls use a 60-second HTTP timeout and at most two attempts. Embeddings use `gemini-embedding-001` with 1536 dimensions to match pgvector.

Existing vectors created by another provider cannot be compared with Gemini vectors, even though both use 1536 dimensions. Once `GEMINI_API_KEY` is configured, regenerate them with `docker compose exec api python -m app.reindex_embeddings`. This command updates vectors in batches and can be safely rerun if the free-tier quota is reached.

## API outline

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/auth/signup`, `/auth/login` | Create account or return a bearer token |
| GET | `/me` | Current user |
| PUT | `/documents?filename=notes.pdf` | Stream one raw file with a URL-encoded filename |
| POST / GET | `/documents` | Upload one multipart `file` / list processing status |
| DELETE | `/documents/{id}` | Delete one of your uploaded notes and its indexed chunks |
| POST | `/tools/search` | Search the signed-in user's notes |
| GET | `/conversations`, `/conversations/{id}` | List and load saved study sessions |
| POST | `/chat/stream` | Stream assistant tokens, citations, and quiz events over SSE |
| GET | `/usage` | Per-user estimated token and cost totals |

All endpoints other than health and auth require `Authorization: Bearer <token>`. A chat stream emits `meta`, `token`, optional `quiz`, and `done` events. Quiz content is returned as structured JSON with a title and questions containing four options, a zero-based correct answer, and an explanation.

## Tests and evaluation

With the database and API running (`docker compose up -d db api`), install backend dependencies and run:

```sh
cd backend
python -m pip install -r requirements.txt
python -m pytest
```

The evaluation set is [eval/questions.json](eval/questions.json). Upload [eval/sample_notes.md](eval/sample_notes.md) and ask its 10 questions to check answer grounding, citations, unknown answers, and quiz structure. Review outputs against each expected behavior when changing the retrieval prompt or model. API calls record provider-reported token counts where available in `cost_logs`; costs are stored as zero because this configuration targets the free tier.

## Public deployment

The repository is containerized for local use. For a public deployment, provision a managed PostgreSQL instance with the `vector` extension, a persistent volume for uploaded files (or replace local storage with object storage), and an API key. Deploy the backend container to a Docker host and the Next.js frontend to a platform that supports Next.js. Set:

- Backend: `DATABASE_URL`, `JWT_SECRET`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_EMBEDDING_MODEL`, `GEMINI_EMBEDDING_DIMENSIONS`, `CORS_ORIGINS` (the deployed frontend origin), and persistent `UPLOAD_DIR`.
- Frontend: `NEXT_PUBLIC_API_URL` to the public API origin at build time.

Then enable the `vector` extension on the database and deploy the API before the frontend. Do not use the development JWT secret or the compose database password publicly. A live URL is not included because this workspace has no hosting account, public database, or API credentials connected.

## Notes on the 3-day build scope

- Day 1: auth, data model, note ingestion, and search.
- Day 2: streamed grounded chat, citations, quiz tool output, and conversation history.
- Day 3: Docker setup, API checks, evaluation set, and deployment configuration.

Use one API process with the bundled ingestion worker. The worker restarts unfinished processing jobs from the original upload after a container restart. For multiple replicas, use a dedicated job queue with exclusive claiming and shared storage.
