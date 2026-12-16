'use client'

import { useEffect, useRef, useState, FormEvent } from 'react'
import { BookOpen, ChevronDown, FileText, GraduationCap, Menu, MessageSquare, Plus, Search, Send, Sparkles, Upload, X, LogOut, CircleHelp, Check, PanelLeftClose, Trash2 } from 'lucide-react'

const API = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'
const uploadTypes = '.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv,.md,.markdown,.png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff,.gif'
const uploadHint = 'PDF, Word, Excel, PowerPoint, TXT, CSV, Markdown or images · 1 GB per file'
const uploadLimit = 1024 ** 3
type Doc = { id: number; name: string; status: string; error?: string; progress?: string }
type Citation = { document: string; page: number }
type Quiz = { title: string; questions: { question: string; options: string[]; answer: number; explanation: string }[] }
type Message = { role: 'user' | 'assistant'; content: string; citations?: Citation[]; quiz?: Quiz }
type Conversation = { id: number; title: string }

export default function Home() {
  const [token, setToken] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [authMode, setAuthMode] = useState<'login' | 'signup'>('signup')
  const [authError, setAuthError] = useState('')
  const [docs, setDocs] = useState<Doc[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [activeConversation, setActiveConversation] = useState<number | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [uploading, setUploading] = useState('')
  const [statusError, setStatusError] = useState(false)
  const processing = docs.find(d => d.status === 'processing' && d.progress !== 'Queued')
    || docs.find(d => d.status === 'processing')
  const tracking = !!processing || docs.some(d => !!d.progress)
  const currentUpload = useRef<XMLHttpRequest | null>(null)
  const [deletingDoc, setDeletingDoc] = useState<number | null>(null)
  const [mobileNav, setMobileNav] = useState(false)
  const [showLibrary, setShowLibrary] = useState(true)
  const [selectedQuiz, setSelectedQuiz] = useState<Record<string, number>>({})
  const [checkedQuiz, setCheckedQuiz] = useState<Record<string, boolean>>({})
  const bottom = useRef<HTMLDivElement>(null)
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => { const saved = localStorage.getItem('pagewise_token'); if (saved) setToken(saved) }, [])
  useEffect(() => { if (token) { localStorage.setItem('pagewise_token', token); refresh() } else localStorage.removeItem('pagewise_token') }, [token])
  useEffect(() => {
    if (!token || !tracking) return
    let active = true
    let timer: number
    async function checkStatus() {
      try {
        const response = await request('/documents', { signal: AbortSignal.timeout(10000) })
        const list = await response.json()
        if (active) { setDocs(list); setStatusError(false) }
      } catch {
        if (active) setStatusError(true)
      }
      if (active) timer = window.setTimeout(checkStatus, 2500)
    }
    timer = window.setTimeout(checkStatus, 1000)
    return () => { active = false; window.clearTimeout(timer) }
  }, [token, tracking])
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, busy])

  async function request(path: string, init: RequestInit = {}) {
    const headers = new Headers(init.headers)
    if (token) headers.set('Authorization', `Bearer ${token}`)
    if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
    const response = await fetch(`${API}${path}`, { ...init, headers })
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || 'Something went wrong')
    return response
  }

  async function refresh() {
    try {
      const [d, c, me] = await Promise.all([request('/documents'), request('/conversations'), request('/me')])
      setDocs(await d.json()); setConversations(await c.json()); setEmail((await me.json()).email)
    } catch { setToken('') }
  }

  async function authenticate(e: FormEvent) {
    e.preventDefault(); setAuthError('')
    try {
      const res = await fetch(`${API}/auth/${authMode}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password }) })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || 'Could not continue')
      setEmail(data.user.email)
      setToken(data.access_token)
    } catch (error) { setAuthError(error instanceof Error ? error.message : 'Could not continue') }
  }

  async function openConversation(id: number) {
    try { const res = await request(`/conversations/${id}`); const data = await res.json(); setActiveConversation(id); setMessages(data.messages.map((m: any) => ({ ...m, citations: m.payload?.citations || [], quiz: m.payload?.quiz || (m.kind === 'quiz' ? m.payload : undefined) }))) }
    catch { setMessages([]) }
    setMobileNav(false)
  }

  function newChat() { setActiveConversation(null); setMessages([]); setDraft(''); setMobileNav(false) }

  async function sendMessage(text = draft) {
    const clean = text.trim(); if (!clean || busy) return
    setDraft(''); setBusy(true)
    setMessages(old => [...old, { role: 'user', content: clean }, { role: 'assistant', content: '' }])
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
    const controller = new AbortController()
    try {
      const response = await request('/chat/stream', {
        method: 'POST',
        body: JSON.stringify({ message: clean, conversation_id: activeConversation }),
        signal: controller.signal,
      })
      reader = response.body?.getReader()
      if (!reader) throw new Error('Streaming is not supported in this browser')
      const decoder = new TextDecoder()
      let buffer = ''; let assistant = ''; let citations: Citation[] = []; let quiz: Quiz | undefined
      let terminal = false
      const handleEvent = (event: string) => {
        const type = event.match(/^event:\s*(.+)$/m)?.[1]
        const raw = event.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trimStart()).join('\n')
        if (!type || !raw) return
        const data = JSON.parse(raw)
        if (type === 'meta') { citations = data.citations; setActiveConversation(data.conversation_id) }
        if (type === 'token') {
          assistant += data.text
          setMessages(old => old.map((m, i) => i === old.length - 1 ? { ...m, content: assistant } : m))
        }
        if (type === 'quiz') { quiz = data; setMessages(old => old.map((m, i) => i === old.length - 1 ? { ...m, quiz } : m)) }
        if (type === 'error') throw new Error(data.message)
        if (type === 'done') terminal = true
      }
      while (!terminal) {
        const { value, done } = await reader.read()
        if (done) {
          buffer += decoder.decode()
          if (buffer.trim()) handleEvent(buffer)
          break
        }
        buffer += decoder.decode(value, { stream: true })
        const events = buffer.split(/\r?\n\r?\n/)
        buffer = events.pop() || ''
        for (const event of events) {
          handleEvent(event)
          if (terminal) break
        }
      }
      if (!terminal) throw new Error('The server closed the response before finishing. Please try again.')
      setMessages(old => old.map((m, i) => i === old.length - 1 ? { ...m, citations, quiz } : m))
      refresh()
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Could not send message'
      setMessages(old => old.map((m, i) => i === old.length - 1 ? { ...m, content: message } : m))
    } finally {
      if (reader) await reader.cancel().catch(() => {})
      controller.abort()
      setBusy(false)
    }
  }

  function uploadFile(file: File, label: string) {
    return new Promise<Doc>((resolve, reject) => {
      const xhr = currentUpload.current = new XMLHttpRequest()
      xhr.open('PUT', `${API}/documents?filename=${encodeURIComponent(file.name)}`)
      xhr.setRequestHeader('Authorization', `Bearer ${token}`)
      xhr.setRequestHeader('Content-Type', 'application/octet-stream')
      xhr.responseType = 'json'
      xhr.upload.onprogress = event => {
        if (event.lengthComputable) setUploading(`${label} ${Math.round(100 * event.loaded / event.total)}%`)
      }
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response)
        else reject(new Error(xhr.response?.detail || 'Upload failed'))
      }
      xhr.onerror = () => reject(new Error('Connection interrupted. Please retry this file.'))
      xhr.onabort = () => reject(new DOMException('Upload cancelled', 'AbortError'))
      xhr.send(file)
    })
  }

  async function uploadFiles(files: FileList | null) {
    if (!files?.length || currentUpload.current) return
    const selected = Array.from(files)
    const failures: string[] = []
    setShowLibrary(true)
    try {
      for (const [index, file] of selected.entries()) {
        try {
          if (!uploadTypes.split(',').includes(file.name.slice(file.name.lastIndexOf('.')).toLowerCase())) throw new Error(uploadHint)
          if (!file.size || file.size > uploadLimit) throw new Error('Choose a nonempty file up to 1 GB.')
          const label = `Uploading ${index + 1}/${selected.length} ${file.name}`
          setUploading(label)
          const saved = await uploadFile(file, label)
          setDocs(old => [saved, ...old.filter(doc => doc.id !== saved.id)])
        } catch (error) {
          if (error instanceof DOMException && error.name === 'AbortError') break
          failures.push(`${file.name} - ${error instanceof Error ? error.message : 'Upload failed'}`)
        }
      }
    } finally {
      currentUpload.current = null
      setUploading('')
      if (fileInput.current) fileInput.current.value = ''
      request('/documents').then(d => d.json()).then(setDocs).catch(() => {})
    }
    if (failures.length) alert(failures.join('\n'))
  }

  async function deleteDocument(doc: Doc) {
    if (!window.confirm(`Delete “${doc.name}” and its indexed notes?`)) return
    setDeletingDoc(doc.id)
    try {
      await request(`/documents/${doc.id}`, { method: 'DELETE' })
      setDocs(old => old.filter(item => item.id !== doc.id))
    } catch (error) {
      alert(error instanceof Error ? error.message : 'Could not delete this file')
    } finally { setDeletingDoc(null) }
  }

  if (!token) return <main className="auth-page">
    <div className="auth-art"><div className="art-top"><span className="brand-mark"><BookOpen size={18} /></span><span>pagewise</span></div><div className="art-content"><div className="orbit orbit-one"/><div className="orbit orbit-two"/><div className="paper-card paper-a"><span className="paper-line short"/><span className="paper-line"/><span className="paper-line medium"/><span className="highlight"/><span className="paper-line"/><span className="paper-line short"/></div><div className="paper-card paper-b"><Sparkles size={20}/><p>Make sense<br/>of what you study.</p><span>YOUR NOTES, IN FOCUS</span></div><div className="art-caption"><span className="caption-dot"/> YOUR STUDY SPACE, REIMAGINED</div></div><div className="art-bottom">A quieter way to learn what matters.</div></div>
    <div className="auth-form-wrap"><div className="auth-mini"><span className="brand-mark"><BookOpen size={17} /></span> pagewise</div><div className="auth-form"><div className="eyebrow">YOUR PERSONAL STUDY COMPANION</div><h1>{authMode === 'signup' ? 'Make room to understand.' : 'Welcome back.'}</h1><p className="auth-subtitle">{authMode === 'signup' ? 'Bring your notes. We’ll help you make sense of them.' : 'Pick up where your curiosity left off.'}</p><form onSubmit={authenticate}><label>Email address</label><input type="email" placeholder="you@example.com" value={email} onChange={e => setEmail(e.target.value)} required/><label>Password</label><input type="password" placeholder="At least 8 characters" value={password} onChange={e => setPassword(e.target.value)} minLength={8} required/><button className="primary auth-submit">{authMode === 'signup' ? 'Create your account' : 'Sign in'} <span>→</span></button>{authError && <div className="auth-error">{authError}</div>}</form><div className="auth-switch">{authMode === 'signup' ? 'Already have an account?' : 'New to Pagewise?'} <button onClick={() => { setAuthMode(authMode === 'signup' ? 'login' : 'signup'); setAuthError('') }}>{authMode === 'signup' ? 'Sign in' : 'Create an account'}</button></div><div className="auth-note"><span>✳</span> Your notes stay yours. Always.</div></div></div>
  </main>

  return <main className="app-shell">
    {mobileNav && <button className="scrim" onClick={() => setMobileNav(false)} aria-label="Close menu"/>}
    <aside className={`sidebar ${mobileNav ? 'sidebar-open' : ''}`}>
      <div className="side-brand"><span className="brand-mark"><BookOpen size={17}/></span><span>pagewise</span><button className="icon-button side-hide" onClick={() => setMobileNav(false)}><X size={17}/></button></div>
      <button className="new-chat" onClick={newChat}><Plus size={16}/> New study session <span>⌘ K</span></button>
      <div className="side-label">YOUR SPACE</div>
      <button className="nav-item active"><MessageSquare size={16}/> Study chat</button>
      <button className="nav-item" onClick={() => setShowLibrary(!showLibrary)}><BookOpen size={16}/> My library <ChevronDown className={`nav-chevron ${showLibrary ? '' : 'turned'}`} size={14}/></button>
      {showLibrary && <div className="library-list">{docs.map(doc => <div key={doc.id}><div className="doc-row"><FileText size={15}/><span title={doc.name}>{doc.name}</span><i className={`status ${doc.status}`} title={doc.error || doc.status}/><button className="delete-doc" title={`Delete ${doc.name}`} aria-label={`Delete ${doc.name}`} disabled={deletingDoc === doc.id} onClick={() => deleteDocument(doc)}><Trash2 size={13}/></button></div>{doc.progress && <p className="doc-progress">{doc.status === 'ready' && 'Ready / '}{doc.progress}</p>}{doc.error && <p className="doc-notice" role="status">{doc.error}</p>}</div>)}{docs.length === 0 && <p className="empty-library">Your notes will live here.</p>}<button className="add-notes" title={uploadHint} onClick={() => fileInput.current?.click()}><Plus size={14}/> Add notes</button></div>}
      <div className="side-label recent-label">RECENT</div>
      <div className="recent-list">{conversations.map(c => <button key={c.id} className={`recent-item ${activeConversation === c.id ? 'selected' : ''}`} onClick={() => openConversation(c.id)}><MessageSquare size={14}/><span>{c.title}</span></button>)}{conversations.length === 0 && <p className="empty-library">No sessions yet.</p>}</div>
      <div className="side-footer"><div className="avatar">{email?.[0]?.toUpperCase() || 'S'}</div><div className="user-meta"><strong>{email || 'Student'}</strong><span>Personal workspace</span></div><button className="icon-button logout" title="Sign out" onClick={() => { setToken(''); setEmail(''); setMessages([]) }}><LogOut size={16}/></button></div>
    </aside>
    <section className="main-panel">
      <header className="topbar"><button className="icon-button mobile-menu" onClick={() => setMobileNav(true)}><Menu size={19}/></button><div className="crumb"><span>Study room</span><span className="crumb-slash">/</span><b>{activeConversation ? conversations.find(c => c.id === activeConversation)?.title || 'Study session' : 'New session'}</b></div><div className="topbar-right"><span className="private-pill"><span/> Private workspace</span><button className="help-button" title="Ask about your notes"><CircleHelp size={17}/></button></div></header>
      <div className={`chat-area ${messages.length ? 'has-messages' : ''}`}>
        {messages.length === 0 ? <div className="welcome"><div className="welcome-icon"><Sparkles size={23}/></div><div className="welcome-eyebrow">A FRESH PAGE</div><h1>What are you learning<br/>today?</h1><p>Your notes are the source. Ask anything, or let’s test what you know.</p><div className="suggestions"><button onClick={() => sendMessage('Summarize my notes')}><span className="suggestion-icon mint"><FileText size={17}/></span><span><b>Find the big picture</b><small>Summarize my notes</small></span><span className="suggestion-arrow">↗</span></button><button onClick={() => sendMessage('Quiz me on my notes')}><span className="suggestion-icon peach"><GraduationCap size={18}/></span><span><b>Practice what I know</b><small>Make me a quick quiz</small></span><span className="suggestion-arrow">↗</span></button><button onClick={() => sendMessage('What are the key concepts in my notes?')}><span className="suggestion-icon lilac"><Search size={17}/></span><span><b>Get unstuck</b><small>Explain a key concept</small></span><span className="suggestion-arrow">↗</span></button></div><div className="welcome-source"><span className="source-icon"><FileText size={15}/></span><span>{docs.length ? <><b>{docs.filter(d => d.status === 'ready').length} notes ready</b> · grounded answers with page citations</> : <>{uploadHint}</>}</span><button onClick={() => fileInput.current?.click()}>{docs.length ? 'Add notes' : 'Upload notes'} <span>→</span></button></div></div> : <div className="message-list">{messages.map((m, i) => <div className={`message-row ${m.role}`} key={i}><div className={`message-avatar ${m.role}`}>{m.role === 'assistant' ? <BookOpen size={15}/> : (email?.[0]?.toUpperCase() || 'S')}</div><div className="message-body"><div className="message-label">{m.role === 'assistant' ? 'PAGEWISE' : 'YOU'}</div><div className="message-content">{m.content || (busy && i === messages.length - 1 ? <span className="typing"><i/><i/><i/></span> : '')}</div>{m.citations?.length ? <div className="citations"><span>FROM YOUR NOTES</span>{m.citations.map((c, j) => <span className="citation-chip" key={j}><FileText size={12}/>{c.document} <b>p. {c.page}</b></span>)}</div> : null}{m.quiz && <QuizCard quiz={m.quiz} id={`${i}`} selected={selectedQuiz} checked={checkedQuiz} onSelect={(key, val) => setSelectedQuiz(old => ({ ...old, [key]: val }))} onCheck={key => setCheckedQuiz(old => ({ ...old, [key]: true }))}/>}</div></div>)}<div ref={bottom}/></div>}
      </div>
      <div className="composer-wrap"><div className="composer"><textarea value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage() } }} placeholder="Ask something about your notes…" rows={1}/><div className="composer-tools"><div className="composer-hint"><button title={uploadHint} onClick={() => fileInput.current?.click()}><Plus size={17}/></button><span><i/> {docs.some(d => d.status === 'ready') ? `${docs.filter(d => d.status === 'ready').length} sources connected` : 'Add notes to get started'}</span></div><button className="send-button" disabled={!draft.trim() || busy} onClick={() => sendMessage()}><Send size={15}/></button></div></div><div className="composer-foot">PAGEWISE CAN MAKE MISTAKES · CHECK THE CITED PAGE</div></div>
    </section>
    <input ref={fileInput} type="file" accept={uploadTypes} disabled={!!uploading} multiple hidden onChange={e => uploadFiles(e.target.files)}/>
    {(uploading || processing || (tracking && statusError)) && <div className="toast" role="status">
      <span className="spinner"/>
      <span>{uploading || (statusError ? 'Cannot check file status. Retrying...' : `${processing?.progress || 'Uploaded'} - ${processing?.name}`)}</span>
      {uploading && <button onClick={() => currentUpload.current?.abort()}>Cancel</button>}
    </div>}
  </main>
}

function QuizCard({ quiz, id, selected, checked, onSelect, onCheck }: { quiz: Quiz; id: string; selected: Record<string, number>; checked: Record<string, boolean>; onSelect: (key: string, value: number) => void; onCheck: (key: string) => void }) {
  return <div className="quiz-card"><div className="quiz-top"><span className="quiz-icon"><GraduationCap size={17}/></span><div><b>{quiz.title}</b><small>{quiz.questions.length} QUESTIONS · FROM YOUR NOTES</small></div><span className="quiz-tag">QUICK QUIZ</span></div>{quiz.questions.map((q, qi) => { const key = `${id}-${qi}`; return <div className="quiz-question" key={key}><div className="question-number">0{qi + 1}</div><div className="question-main"><b>{q.question}</b><div className="quiz-options">{q.options.map((option, oi) => <button className={`quiz-option ${selected[key] === oi ? 'picked' : ''} ${checked[key] && oi === q.answer ? 'correct' : ''} ${checked[key] && selected[key] === oi && oi !== q.answer ? 'wrong' : ''}`} onClick={() => !checked[key] && onSelect(key, oi)} key={oi}><span>{String.fromCharCode(65 + oi)}</span>{option}{checked[key] && oi === q.answer && <Check size={15}/>}</button>)}</div>{checked[key] && <div className={`quiz-explanation ${selected[key] === q.answer ? 'right' : 'incorrect'}`}>{selected[key] === q.answer ? 'That’s right. ' : 'Not quite. '}{q.explanation}</div>}{!checked[key] && <button className="check-answer" disabled={selected[key] === undefined} onClick={() => onCheck(key)}>Check answer <span>→</span></button>}</div></div>})}</div>
}
