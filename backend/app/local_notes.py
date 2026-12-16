"""Generate quizzes, answers and summaries directly from note text."""

import heapq
import re
from collections import Counter, defaultdict, deque
from operator import itemgetter

STOP_WORDS = set("""
about after again also among because before being between could does during each from
have into more most other over same some such than that their them then there these
they this those through under very what when where which while with would your the
and for are was were will you not but its has had can may our who how why natural
resources chapter india world people notes figure fig page pages
""".split())
PROMPT_OR_HEADING = re.compile(
    r"^(?:fig(?:ure)?\.?\s*\d*|chapter\s*\d*|the big questions|"
    r"think about it|let['’]s explore|don['’]t miss out|did you know|"
    r"activity|observe\b|what might\b|how do we\b|\d+\.)",
    re.I,
)
SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])\s+|\n+")
WORD_PATTERN = re.compile(r"[A-Za-z][A-Za-z'-]{2,}")
QUIZ_WORD_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z'-]{3,}\b")
PDF_ARTIFACTS = re.compile(
    r"\b(?:CHAPTER\s*\d+\.?indd\s*\d*|Reprint\s+\d{4}-\d{2}|The Big Questions|"
    r"\d{1,2}[-/]\w{3}[-/]\d{2,4}\s+\d{1,2}:\d{2}:\d{2}\s+[AP]M|"
    r"(?:page\s*)?\d{1,4}\s*(?:of|/)\s*\d{1,4}|"
    r"\d+\s+India and the World: Land and the People\s+\d+\s*[–-]?\s*Natural Resources and Their Use)\b",
    re.I,
)
QUIZ_TITLE = "Notes practice quiz"
QUIZ_SIZE = 10


def clean_note_text(text: str, *, keep_chapters: bool = True) -> str:
    """Strip common PDF headers, timestamps and page numbers."""
    text = text.replace("\ufffd", " ").replace("\x00", " ")
    text = PDF_ARTIFACTS.sub(" ", " ".join(text.split()))
    if not keep_chapters:
        text = re.sub(r"\bCHAPTER\s*\d+\b", " ", text, flags=re.I)
    return " ".join(text.split())


def _sentences(contexts: list[dict], *, allow_questions: bool = False):
    """Keep the first citation for each complete sentence."""
    seen = set()
    for context in contexts:
        for raw in SENTENCE_SPLIT_PATTERN.split(context["content"]):
            sentence = clean_note_text(raw, keep_chapters=False).strip(" -•▪◦")
            if not sentence.endswith((".", "!", "?")) or PROMPT_OR_HEADING.match(sentence):
                continue
            if not allow_questions and "?" in sentence:
                continue
            key = sentence.casefold()
            if key not in seen:
                seen.add(key)
                yield sentence, context


def _quiz_options(vocabulary: list[str], target: str, index: int) -> tuple[list[str], int]:
    """Pick three alternatives and rotate the correct answer through A–D."""
    pool = [vocabulary[(index + i) % len(vocabulary)] for i in range(4)]
    options = [word for word in pool if word != target][:3]
    correct = index % 4
    options.insert(correct, target)
    return options, correct


def make_local_quiz(contexts: list[dict], count: int = QUIZ_SIZE) -> dict:
    statements = deque()
    frequency = Counter()
    for sentence, context in _sentences(contexts):
        words = QUIZ_WORD_PATTERN.findall(sentence.lower())
        if not 9 <= len(words) <= 45 and " = " not in sentence:
            continue
        terms = list(dict.fromkeys(word for word in words if word not in STOP_WORDS))
        if terms:
            frequency.update(terms)
            statements.append((sentence, context, terms))

    vocabulary = list(frequency)
    questions, seen = [], set()

    while statements and len(questions) < count and len(vocabulary) >= 4:
        sentence, context, terms = statements.popleft()
        target = max(terms, key=lambda word: (frequency[word], len(word)))
        terms.remove(target)
        if terms:
            statements.append((sentence, context, terms))

        question = re.sub(rf"\b{re.escape(target)}\b", "_____", sentence, count=1, flags=re.I)
        if question == sentence or question in seen:
            continue
        seen.add(question)
        options, correct = _quiz_options(vocabulary, target, len(questions))
        questions.append({
            "question": f"Fill in the blank: {question}",
            "options": options,
            "answer": correct,
            "explanation": f"The notes state this on page {context['page']} of {context['document']}.",
        })
    return {"title": QUIZ_TITLE, "questions": questions}


def _matches(contexts: list[dict], query: set[str]):
    for sentence, context in _sentences(contexts, allow_questions=True):
        words = WORD_PATTERN.findall(sentence.lower())
        if len(words) < 8 and " = " not in sentence:
            continue
        score = len(query.intersection(words))
        if score or not query:
            yield score, f"• {sentence} [{context['document']}, p. {context['page']}]"


def local_answer(message: str, contexts: list[dict]) -> str:
    query = set(WORD_PATTERN.findall(message.lower())) - STOP_WORDS
    matches = heapq.nlargest(3, _matches(contexts, query), key=itemgetter(0))
    if matches:
        return "Here are the relevant points from your notes:\n\n" + "\n".join(line for _, line in matches)
    if query:
        return "I could not find a complete, relevant sentence in your notes for that question. Try rephrasing it with a key term from the notes."
    return "I found matching pages, but could not extract a complete sentence to answer reliably."


def local_summary(
    contexts: list[dict],
    reason: str = "Gemini service unavailable",
) -> str:
    """Select representative sentences from each five-page section."""
    sections = defaultdict(lambda: defaultdict(list))
    for sentence, context in _sentences(contexts):
        words = WORD_PATTERN.findall(sentence.lower())
        if not 8 <= len(words) <= 60 and " = " not in sentence:
            continue
        terms = [word for word in words if word not in STOP_WORDS]
        if len(terms) >= 4 or (" = " in sentence and terms):
            page = int(context["page"])
            start = page - (page - 1) % 5
            unique_terms = tuple(dict.fromkeys(terms))
            sections[context["document"], start][page].append((sentence, unique_terms))

    if not sections:
        return "I found the notes, but their extracted text is too fragmented to summarize reliably."

    output = [f"LOCAL FALLBACK SUMMARY — {reason}; extractive, no LLM output was used"]
    for (document, start), by_page in sections.items():
        frequency = Counter(term for items in by_page.values() for _, terms in items for term in terms)

        def relevance(candidate):
            _, terms = candidate
            return sum(frequency[term] for term in terms) / len(terms)

        pages = sorted(by_page)
        output.append(f"\n{document} — pages {start}–{pages[-1]}")
        if len(pages) > 3:
            pages = [pages[0], pages[len(pages) // 2], pages[-1]]
        for page in pages:
            sentence, _ = max(by_page[page], key=relevance)
            output.append(f"• {sentence} [{document}, p. {page}]")
        output.append("Key concepts: " + ", ".join(term for term, _ in frequency.most_common(5)))
    return "\n".join(output)
