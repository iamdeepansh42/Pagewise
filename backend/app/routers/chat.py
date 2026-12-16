import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..chat_service import (
    ANSWER_PROMPT,
    fallback_answer,
    is_quiz_request,
    is_summary_request,
    contextual_retrieval_query,
    make_quiz,
    resolve_quiz_followup,
    saved_quiz_from_payload,
    summarize_notes,
)
from ..config import settings
from ..db import SessionLocal
from ..dependencies import authenticated_user, get_db
from ..gemini import failure_reason, record_usage, stream_text
from ..models import Conversation, Message, User
from ..schemas import ChatRequest
from ..services import search_notes, summary_notes

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/conversations")
def list_conversations(db: Session = Depends(get_db), user: User = Depends(authenticated_user)):
    conversations = db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.created_at.desc())
    ).all()
    return [
        {"id": item.id, "title": item.title, "created_at": item.created_at.isoformat()}
        for item in conversations
    ]


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(authenticated_user),
):
    conversation = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user.id,
        )
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {
        "id": conversation.id,
        "title": conversation.title,
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "kind": message.kind,
                "payload": json.loads(message.payload) if message.payload else None,
                "created_at": message.created_at.isoformat(),
            }
            for message in conversation.messages
        ],
    }


@router.post("/chat/stream")
def chat_stream(
    data: ChatRequest,
    db: Session = Depends(get_db),
    user: User = Depends(authenticated_user),
):
    if data.conversation_id:
        conversation = db.scalar(
            select(Conversation).where(
                Conversation.id == data.conversation_id,
                Conversation.user_id == user.id,
            )
        )
        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
    else:
        conversation = Conversation(user_id=user.id, title=data.message[:64])
        db.add(conversation)
        db.commit()
        db.refresh(conversation)

    conversation_id = conversation.id
    user_id = user.id
    user_message = Message(conversation_id=conversation_id, role="user", content=data.message)
    db.add(user_message)
    db.commit()
    current_message_id = user_message.id

    def emit(event: str, payload: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def generate():
        stream_db = SessionLocal()
        try:
            summary_request = is_summary_request(data.message)
            quiz_request = is_quiz_request(data.message)
            prior_messages = stream_db.scalars(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.id.desc())
                .limit(100)
            ).all()
            prior_messages = [item for item in prior_messages if item.id != current_message_id]
            history = [
                {"role": item.role, "content": item.content}
                for item in reversed(prior_messages)
            ]
            quiz_message = stream_db.scalar(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.role == "assistant",
                    Message.kind == "quiz",
                )
                .order_by(Message.id.desc())
                .limit(1)
            )
            latest_quiz = saved_quiz_from_payload(quiz_message.payload) if quiz_message else None
            is_quiz_followup, quiz_followup_answer = resolve_quiz_followup(
                data.message, latest_quiz, history
            )

            retrieval_query = data.message
            sampled = False
            if is_quiz_followup:
                contexts = []
            elif summary_request or quiz_request:
                contexts, sampled = summary_notes(stream_db, user_id, 80 if quiz_request else 240)
            else:
                retrieval_query = contextual_retrieval_query(data.message, history)
                contexts = search_notes(stream_db, user_id, retrieval_query)
            citations = list(dict.fromkeys(
                (context["document"], context["page"]) for context in contexts
            ))[:20]
            citation_items = [{"document": name, "page": page} for name, page in citations]
            yield emit("meta", {"conversation_id": conversation_id, "citations": citation_items})

            answer, kind, quiz = "", "text", None
            if is_quiz_followup:
                answer = quiz_followup_answer or "I could not resolve that quiz follow-up."
                for start in range(0, len(answer), 100):
                    yield emit("token", {"text": answer[start:start + 100]})
            elif quiz_request:
                if contexts:
                    quiz = make_quiz(data.message, contexts, stream_db, user_id)
                    if quiz.get("generation_source") == "local_fallback":
                        answer = (
                            f"Gemini unavailable ({quiz.get('generation_note', 'unknown error')}); "
                            "I made a local fallback quiz from your notes."
                        )
                    else:
                        answer = "I made a Gemini quiz from your notes. Choose an answer to check your understanding."
                    kind = "quiz"
                    yield emit("quiz", quiz)
                else:
                    answer = "I could not find ready notes to make a quiz from. Upload notes or try again once processing is complete."
                yield emit("token", {"text": answer})
            elif summary_request and contexts:
                answer, _ = summarize_notes(contexts, stream_db, user_id)
                for start in range(0, len(answer), 100):
                    yield emit("token", {"text": answer[start:start + 100]})
            elif settings.gemini_enabled and contexts:
                answer = yield from _stream_gemini_answer(
                    stream_db, user_id, conversation_id, retrieval_query, contexts, emit,
                )
            else:
                answer = fallback_answer(retrieval_query, contexts)
                if contexts and not settings.gemini_enabled:
                    answer = "LOCAL FALLBACK RESPONSE — GEMINI_API_KEY is not configured.\n\n" + answer
                for start in range(0, len(answer), 100):
                    yield emit("token", {"text": answer[start:start + 100]})

            if sampled:
                notice = "\n\nThis large library was sampled across its indexed sections."
                answer += notice
                yield emit("token", {"text": notice})
            saved_payload = json.dumps({"citations": citation_items, "quiz": quiz})
            stream_db.add(Message(
                conversation_id=conversation_id,
                role="assistant",
                content=answer,
                kind=kind,
                payload=saved_payload,
            ))
            stream_db.commit()
            yield emit("done", {"conversation_id": conversation_id, "ok": True})
        except Exception:
            stream_db.rollback()
            logger.exception("Chat stream failed for conversation %s", conversation_id)
            yield emit("error", {"message": "The request failed. Please try again."})
            yield emit("done", {"conversation_id": conversation_id, "ok": False})
        finally:
            stream_db.close()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _stream_gemini_answer(stream_db, user_id, conversation_id, prompt, contexts, emit):
    history = stream_db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .limit(9)
    ).all()
    messages = [
        {"role": item.role, "content": item.content}
        for item in reversed(history)
    ]
    system_instruction = ANSWER_PROMPT + "\n\nNOTE EXCERPTS:\n" + json.dumps(contexts, ensure_ascii=False)

    answer = ""
    usage = None
    try:
        for part in stream_text(settings.gemini_model, system_instruction, messages):
            if part.usage_metadata:
                usage = part.usage_metadata
            text = part.text or ""
            if text:
                answer += text
                yield emit("token", {"text": text})
    except Exception as exc:
        if answer:
            raise
        reason = failure_reason(exc)
        logger.warning("Gemini answer generation failed: %s; using local retrieval", reason)
        answer = f"LOCAL FALLBACK RESPONSE — {reason}.\n\n" + fallback_answer(prompt, contexts)
        for start in range(0, len(answer), 100):
            yield emit("token", {"text": answer[start:start + 100]})
        return answer

    if not answer.strip():
        reason = "Gemini returned an empty response"
        logger.warning("%s; using local retrieval", reason)
        answer = f"LOCAL FALLBACK RESPONSE — {reason}.\n\n" + fallback_answer(prompt, contexts)
        for start in range(0, len(answer), 100):
            yield emit("token", {"text": answer[start:start + 100]})
        return answer

    if usage:
        record_usage(stream_db, user_id, settings.gemini_model, usage)
    return answer
