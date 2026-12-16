# Pagewise – AI-Powered Study Platform

An AI-powered study platform designed to help users organize learning materials, interact with documents, and improve their learning experience using Generative AI.

## Overview

Pagewise is a full-stack AI-powered study platform that combines document management with intelligent AI capabilities. It aims to make studying more interactive by allowing users to work with their learning materials through an AI-assisted interface.

## Key Features

- **AI-Powered Study Assistant:** Interact with learning materials using AI.
- **Document Management:** Upload and organize study documents.
- **Document Processing:** Extract and process content from supported documents.
- **AI-Based Responses:** Generate context-aware responses using Google Gemini.
- **Vector Search:** Support semantic retrieval using PostgreSQL and pgvector.

*Note: Confirm each feature against the current implementation before publishing.*

## Tech Stack

### Frontend
- Next.js
- React
- TypeScript
- CSS

### Backend
- Python
- FastAPI
- SQLAlchemy

### AI & Machine Learning
- Google Gemini API
- Embeddings
- Retrieval-Augmented Generation (RAG)

### Database & Infrastructure
- PostgreSQL
- pgvector
- Docker
- Docker Compose

## Project Structure

```text
Pagewise/
├── backend/
│   ├── app/
│   │   ├── routers/
│   │   ├── chat_service.py
│   │   ├── extraction.py
│   │   ├── gemini.py
│   │   ├── main.py
│   │   ├── models.py
│   │   ├── services.py
│   │   └── vision.py
│   ├── tests/
│   ├── Dockerfile
│   └── requirements.txt
│
├── frontend/
│   ├── app/
│   ├── public/
│   ├── Dockerfile
│   └── package.json
│
├── eval/
├── docker-compose.yml
├── .env.example
├── .gitignore
└── README.md
```

## Installation and Setup

### Prerequisites

- Python
- Node.js and npm
- Docker Desktop
- Google Gemini API key

### Environment Configuration

Create a `.env` file using the project's `.env.example` as a reference and configure the required environment variables.

Never commit API keys or passwords to GitHub.

### Run the Application

Start the services using Docker Compose:

```bash
docker compose up --build
```

Check the project configuration for the actual frontend and backend URLs and available API endpoints.

## Future Improvements

- Enhanced document understanding
- Improved AI-powered learning assistance
- Additional document formats
- Better study progress tracking

## Author

**Deepansh Shrivastava**

GitHub: https://github.com/iamdeepansh42

---

⭐ If you find this project interesting, consider giving the repository a star!
