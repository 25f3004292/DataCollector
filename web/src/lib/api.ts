// Typed client for the local Python server. Every write carries X-InfoCollector so other websites can't drive it.

export type Depth = "quick" | "standard" | "deep"

export interface Chat { id: number; title: string; created: number; updated: number; pinned: boolean; messages?: number; kind?: "chat" | "tutor" }

export interface TutorProfile {
  goal: string; level: string; known: string; style: string; collect: boolean
  material?: string; material_name?: string
}
export interface ExtractedMaterial { filename: string; text: string; chars: number; truncated: boolean }
export interface TutorDoc { url: string; title: string; source: string; kind: string; license: string }
export interface TutorModule { title: string; summary: string; objectives: string[]; docs: TutorDoc[]; done: boolean }
export interface Syllabus {
  title: string; intro: string; assumed_known: string[]; coverage: { topic: string; why: string; docs: number }[]
  collected: number; modules: TutorModule[]
}
export interface TutorCourse { chat_id: number; profile: TutorProfile; syllabus: Syllabus | null; module: number }

export interface TopicPlan { name: string; query: string; include_courses: boolean; count?: number }
export interface Plan { intent: "collect" | "question" | "search" | "chat"; topics: TopicPlan[]; more?: boolean; title: string; note: string }
export interface StatRow { source: string; fetched: number; kept: number; added: number; error: string }
export interface TopicStats { topic: string; added: number; fetched: number; known?: number; wanted?: number; rows: StatRow[]; seconds: number }
export interface Source {
  n: number; topic: string; title: string; url: string; source?: string; kind?: string; tier?: string
  score?: number | null; year?: string; snippet?: string; new_to_chat?: boolean; collected_now?: boolean
}
export interface MessageMeta {
  depth?: Depth; plan?: Plan; stats?: TopicStats[]; sources?: Source[]; cancelled?: boolean; error?: string; model?: string
  files?: FilesSummary
}
export interface Message { id: number; chat_id: number; role: "user" | "assistant"; content: string; meta: MessageMeta; ts: number }

export interface ApiKey {
  id: string; label: string; masked: string; enabled: boolean; source: "dashboard" | "env"
  status: "ok" | "unused" | "cooling" | "invalid" | "disabled"; cooldown_s: number; last_error: string
  calls: number; failures: number
}
export interface Status {
  provider: "gemini" | "claude" | null; llm: string; keys: ApiKey[]; keys_ready: number
  gemini_model: string; gemini_fast_model: string; depths: Depth[]
  store: { docs: number; blocks: number; mb: number }; home: string
  ai_text_policy?: AiTextPolicy; consent?: Consent
}
export type AiTextPolicy = "open-only" | "all"
export interface Consent { version: number; accepted: boolean; accepted_at: number | null }

export interface LibraryItem {
  title: string; url: string; source?: string; kind?: string; tier?: string; score?: number | null
  year?: string; license?: string; snippet?: string; topic?: string
}
export interface Library {
  items: LibraryItem[]; total: number; blocks: { layer: string; topic: string; docs: number }[]
  by_source: Record<string, number>; by_tier: Record<string, number>
}

export interface FileRow {
  id: number; chat_id: number | null; folder: string; path: string; name: string
  category: "Research papers" | "Courses" | string; group: string; section: string; kind: string; title: string
  source: string; source_url: string; page_url: string; size: number; added: number; ext: string; exists: boolean
}
export interface FolderInfo { folder: string; chat_id: number | null; chat_title: string | null; files: number; bytes: number; last: number }
export interface FilesListing { files: FileRow[]; folders: FolderInfo[]; total_bytes: number; root: string }
export interface FilesSummary {
  saved: number; bytes: number; failed: number; papers: number; skipped: number; folder: string
  courses: { name: string; files: number; url: string; license: string }[]
}

export type ReadingStatus = "" | "to-read" | "reading" | "done"
export interface CatalogFile { id: number; name: string; ext: string; size: number; section?: string }
export interface CatalogItem {
  key: string; kind: string; title: string; url: string; source: string; year: string; tier: string
  score: number | null; topic: string; summary: string; authors: string[]; citations?: number | null
  license?: string; full_text?: boolean; added: number; files: CatalogFile[]
  status: ReadingStatus; notes: string; has_notes?: boolean; shelves: number[]
}
export interface Shelf { id: number; name: string; count: number }
export interface CatalogListing {
  items: CatalogItem[]; total: number; shelves: Shelf[]
  topics: { slug: string; name: string; count: number }[]
  counts: { all: number; papers: number; courses: number; notes: number; "to-read": number; reading: number; done: number }
}
export interface CatalogQuery {
  q?: string; shelf?: number; topic?: string; status?: string; kind?: string; notes?: boolean
  sort?: string; limit?: number; offset?: number
}

export type JobEvent =
  | { type: "status"; text: string }
  | { type: "plan" } & Plan
  | { type: "topic_start"; index: number; total: number; name: string; query: string; prior?: number; want?: number }
  | { type: "log"; topic: number; line: string }
  | { type: "topic_done"; index: number; name: string; added: number; fetched: number; known?: number; wanted?: number; rows: StatRow[]; seconds: number }
  | { type: "model"; name: string }
  | { type: "text_reset" }
  | { type: "file_saved"; id: number; name: string; category: string; group: string; section: string; size: number }
  | ({ type: "files_done" } & FilesSummary)
  | { type: "sources"; sources: Source[] }
  | { type: "token"; text: string }
  | { type: "title"; title: string }
  | { type: "syllabus"; syllabus: Syllabus; module: number }
  | { type: "tutor_topics"; topics: { name: string; query: string; why: string }[]; assumed_known: string[] }
  | { type: "error"; text: string }
  | { type: "done"; message: Message }

async function req<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json", "X-InfoCollector": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try { detail = (await res.json()).detail ?? detail } catch { /* not json */ }
    throw new Error(detail)
  }
  return res.json() as Promise<T>
}

export const api = {
  status: () => req<Status>("GET", "/api/status"),
  saveModels: (gemini_model: string, gemini_fast_model: string) =>
    req<Status>("POST", "/api/settings", { gemini_model, gemini_fast_model }),
  saveAiTextPolicy: (ai_text_policy: AiTextPolicy) => req<Status>("POST", "/api/settings", { ai_text_policy }),
  consent: () => req<Consent>("GET", "/api/consent"),
  newCourse: (p: TutorProfile) => req<{ chat: Chat; job_id: string; user_message: Message }>("POST", "/api/tutor", p),
  extractMaterial: (filename: string, data: string) =>
    req<ExtractedMaterial>("POST", "/api/tutor/extract", { filename, data }),
  course: (chatId: number) => req<TutorCourse>("GET", `/api/tutor/${chatId}`),
  jumpModule: (chatId: number, module: number) => req<TutorCourse>("POST", `/api/tutor/${chatId}/module`, { module }),
  acceptRules: () => req<Consent>("POST", "/api/consent"),

  chats: () => req<Chat[]>("GET", "/api/chats"),
  newChat: (title = "New chat") => req<Chat>("POST", "/api/chats", { title }),
  renameChat: (id: number, title: string) => req<Chat>("PATCH", `/api/chats/${id}`, { title }),
  pinChat: (id: number, pinned: boolean) => req<Chat>("PATCH", `/api/chats/${id}`, { pinned }),
  deleteChat: (id: number) => req<{ ok: boolean }>("DELETE", `/api/chats/${id}`),
  messages: (id: number) => req<{ messages: Message[]; active_job: string | null }>("GET", `/api/chats/${id}/messages`),
  send: (id: number, content: string, depth: Depth) =>
    req<{ job_id: string; user_message: Message }>("POST", `/api/chats/${id}/messages`, { content, depth }),
  cancel: (jobId: string) => req<{ ok: boolean }>("POST", `/api/jobs/${jobId}/cancel`),

  keys: () => req<ApiKey[]>("GET", "/api/keys"),
  addKey: (key: string, label: string) => req<ApiKey>("POST", "/api/keys", { key, label }),
  updateKey: (id: string, patch: { label?: string; enabled?: boolean }) => req<ApiKey>("PATCH", `/api/keys/${id}`, patch),
  deleteKey: (id: string) => req<{ ok: boolean }>("DELETE", `/api/keys/${id}`),
  moveKey: (id: string, direction: -1 | 1) => req<ApiKey[]>("POST", `/api/keys/${id}/move`, { direction }),
  testKey: (id: string) => req<{ ok: boolean; ms: number; reply?: string; error?: string; key: ApiKey }>("POST", `/api/keys/${id}/test`),

  library: (q = "", limit = 40, offset = 0) =>
    req<Library>("GET", `/api/library?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`),

  files: (p: { chat_id?: number; q?: string; category?: string } = {}) => {
    const qs = new URLSearchParams()
    if (p.chat_id != null) qs.set("chat_id", String(p.chat_id))
    if (p.q) qs.set("q", p.q)
    if (p.category) qs.set("category", p.category)
    return req<FilesListing>("GET", `/api/files?${qs}`)
  },
  catalog: (p: CatalogQuery = {}) => {
    const qs = new URLSearchParams()
    for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== "" && v !== false) qs.set(k, String(v))
    return req<CatalogListing>("GET", `/api/catalog?${qs}`)
  },
  catalogItem: (key: string) => req<CatalogItem>("GET", `/api/catalog/item?key=${encodeURIComponent(key)}`),
  setCatalog: (key: string, patch: { status?: ReadingStatus; notes?: string }) =>
    req<{ key: string; status: ReadingStatus; notes: string }>("PATCH", "/api/catalog/item", { key, ...patch }),
  createShelf: (name: string) => req<Shelf>("POST", "/api/shelves", { name }),
  renameShelf: (id: number, name: string) => req<Shelf>("PATCH", `/api/shelves/${id}`, { name }),
  deleteShelf: (id: number) => req<{ ok: boolean }>("DELETE", `/api/shelves/${id}`),
  shelve: (id: number, keys: string[], add = true) => req<{ changed: number }>("POST", `/api/shelves/${id}/items`, { keys, add }),

  fileUrl: (id: number, download = false) => `/api/files/${id}/content${download ? "?download=1" : ""}`,
  zipUrl: (ids: number[]) => `/api/files/zip?ids=${ids.join(",")}`,
  reveal: (target: { file_id?: number; folder?: string } = {}) => req<{ ok: boolean; path: string }>("POST", "/api/files/reveal", target),
  deleteFiles: (ids: number[]) => req<{ deleted: number }>("POST", "/api/files/delete", { ids }),

  importList: (filename: string, text: string, topic = "") =>
    req<{ read: number; added: number; topic: string }>("POST", "/api/import", { filename, text, topic }),
}

/** Subscribe to a job's events (replays from `since`, reconnects automatically). Returns an unsubscribe fn. */
export function subscribeJob(jobId: string, onEvent: (e: JobEvent) => void, since = 0): () => void {
  let seen = since
  let es: EventSource | null = null
  let closed = false
  const open = () => {
    es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events?since=${seen}`)
    es.onmessage = (m) => {
      seen += 1
      const ev = JSON.parse(m.data) as JobEvent
      onEvent(ev)
      if (ev.type === "done") { closed = true; es?.close() }
    }
    es.onerror = () => {
      es?.close()
      if (!closed) setTimeout(open, 1500)
    }
  }
  open()
  return () => { closed = true; es?.close() }
}
