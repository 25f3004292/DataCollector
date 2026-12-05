import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { AlertTriangle } from "lucide-react"
import { AnimatedAIChat, type Attachment } from "@/components/ui/animated-ai-chat"
import { AssistantMessage, UserMessage, type TurnView } from "@/components/message"
import { AppSidebar, type View } from "@/components/app-sidebar"
import { LibraryView } from "@/components/library-view"
import { SearchPalette } from "@/components/search-palette"
import { TopBar } from "@/components/top-bar"
import { SettingsDialog } from "@/components/settings-dialog"
import { RulesDialog } from "@/components/rules-dialog"
import { CoursePanel, QuickReplies, TutorSetupDialog } from "@/components/tutor"
import { api, subscribeJob, type Chat, type Depth, type JobEvent, type Message, type Status, type TutorCourse, type TutorProfile } from "@/lib/api"
import { cn } from "@/lib/utils"

const EXAMPLES = [
  "I need information about quantum machine learning and quantum AI",
  "Fundamentals and latest research on world models for reinforcement learning",
  "Lecture notes on information theory and coding theory",
  "/search what have I collected about transformers?",
]

const emptyView = (): TurnView => ({ topics: [], logs: [], sources: [], text: "", live: true })

function applyEvent(v: TurnView, ev: JobEvent): TurnView {
  switch (ev.type) {
    case "status": return { ...v, status: ev.text }
    case "plan": {
      const { type: _t, ...plan } = ev
      return { ...v, plan, topics: plan.topics.map((t) => ({ name: t.name, query: t.query, status: "waiting" })) }
    }
    case "topic_start":
      return { ...v, status: `Collecting "${ev.name}" (${ev.index}/${ev.total})`,
        topics: v.topics.map((t, i) => (i === ev.index - 1 ? { ...t, status: "running" } : t)) }
    case "log": return { ...v, logs: [...v.logs.slice(-400), ev.line] }
    case "topic_done":
      return { ...v, topics: v.topics.map((t, i) => (i === ev.index - 1
        ? { ...t, status: "done", added: ev.added, fetched: ev.fetched, known: ev.known, wanted: ev.wanted,
            rows: ev.rows, seconds: ev.seconds } : t)) }
    case "sources":
      return { ...v, sources: ev.sources,
        topics: v.plan?.intent === "search" ? v.topics.map((t) => ({ ...t, status: "done" })) : v.topics }
    case "token": return { ...v, text: v.text + ev.text }
    case "text_reset": return { ...v, text: "" }
    case "model": return { ...v, model: ev.name }
    case "file_saved": {
      const fl = v.filesLive ?? { count: 0, bytes: 0, last: "" }
      return { ...v, filesLive: { count: fl.count + 1, bytes: fl.bytes + ev.size, last: `${ev.group}${ev.section ? " / " + ev.section : ""} / ${ev.name}` } }
    }
    case "files_done": {
      const { type: _t, ...summary } = ev
      return { ...v, files: summary }
    }
    case "error": return { ...v, error: ev.text }
    default: return v
  }
}

function viewFromMessage(m: Message): TurnView {
  const meta = m.meta ?? {}
  const stats = new Map((meta.stats ?? []).map((s) => [s.topic, s]))
  return {
    plan: meta.plan,
    topics: (meta.plan?.topics ?? []).map((t) => {
      const s = stats.get(t.name)
      return { name: t.name, query: t.query, status: "done" as const, added: s?.added, fetched: s?.fetched,
        known: s?.known, wanted: s?.wanted, rows: s?.rows, seconds: s?.seconds }
    }),
    logs: [],
    sources: meta.sources ?? [],
    text: m.content,
    error: meta.error && !m.content.startsWith("**Something went wrong") ? meta.error : undefined,
    live: false,
    cancelled: meta.cancelled,
    model: meta.model,
    files: meta.files && meta.files.saved ? meta.files : undefined,
  }
}

interface Live { jobId: string; view: TurnView }

export default function App() {
  const [status, setStatus] = useState<Status | null>(null)
  const [offline, setOffline] = useState(false)
  const [chats, setChats] = useState<Chat[]>([])
  const [activeId, setActiveId] = useState<number | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [live, setLive] = useState<Record<number, Live>>({})
  const [depth, setDepth] = useState<Depth>(() => (localStorage.getItem("ic-depth") as Depth) || "standard")
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [rulesOpen, setRulesOpen] = useState(false)
  const [tutorOpen, setTutorOpen] = useState(false)
  const [course, setCourse] = useState<TutorCourse | null>(null)
  const [settingsFocus, setSettingsFocus] = useState<"profile" | "keys" | undefined>()
  const [sideOpen, setSideOpen] = useState(false)                       // mobile drawer
  const [sidebarOpen, setSidebarOpen] = useState(() => localStorage.getItem("ic-sidebar") !== "closed")  // desktop
  const [searchOpen, setSearchOpen] = useState(false)
  const [showLibrary, setShowLibrary] = useState(false)
  const [libraryChat, setLibraryChat] = useState<number | null>(null)
  const [profileName, setProfileName] = useState(() => localStorage.getItem("ic-profile") || "My research")
  const subs = useRef<Record<string, () => void>>({})
  const chatsRef = useRef<Chat[]>([])
  chatsRef.current = chats
  const activeRef = useRef<number | null>(null)
  const threadRef = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  activeRef.current = activeId

  const refreshStatus = useCallback(async () => {
    try { setStatus(await api.status()); setOffline(false) } catch { setOffline(true) }
  }, [])
  const refreshChats = useCallback(async () => {
    try { setChats(await api.chats()) } catch { /* offline banner covers it */ }
  }, [])

  useEffect(() => {
    refreshStatus(); refreshChats()
    const t = setInterval(refreshStatus, 20000)
    return () => { clearInterval(t); Object.values(subs.current).forEach((u) => u()) }
  }, [refreshStatus, refreshChats])

  useEffect(() => { localStorage.setItem("ic-depth", depth) }, [depth])
  useEffect(() => { localStorage.setItem("ic-sidebar", sidebarOpen ? "open" : "closed") }, [sidebarOpen])
  useEffect(() => { localStorage.setItem("ic-profile", profileName) }, [profileName])

  const openSettings = useCallback((focus?: "profile" | "keys") => {
    setSettingsFocus(focus); setSettingsOpen(true); setSideOpen(false)
  }, [])

  // Ctrl/⌘+K search, Ctrl/⌘+, settings
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return
      if (e.key.toLowerCase() === "k") { e.preventDefault(); setSearchOpen((o) => !o) }
      else if (e.key === ",") { e.preventDefault(); openSettings() }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [openSettings])

  const follow = useCallback((chatId: number, jobId: string) => {
    if (subs.current[jobId]) return
    setLive((l) => ({ ...l, [chatId]: { jobId, view: emptyView() } }))
    subs.current[jobId] = subscribeJob(jobId, (ev) => {
      if (ev.type === "title") {
        setChats((cs) => cs.map((c) => (c.id === chatId ? { ...c, title: ev.title } : c)))
        return
      }
      if (ev.type === "syllabus") {
        if (activeRef.current === chatId) setCourse((c) => (c ? { ...c, syllabus: ev.syllabus, module: ev.module } : c))
        return
      }
      if (ev.type === "tutor_topics") return
      if (ev.type === "done") {
        delete subs.current[jobId]
        setLive((l) => { const n = { ...l }; delete n[chatId]; return n })
        if (activeRef.current === chatId) setMessages((ms) => [...ms, ev.message])
        refreshChats(); refreshStatus()
        return
      }
      setLive((l) => (l[chatId] ? { ...l, [chatId]: { ...l[chatId], view: applyEvent(l[chatId].view, ev) } } : l))
    })
  }, [refreshChats, refreshStatus])

  const openChat = useCallback(async (id: number) => {
    setActiveId(id)
    setShowLibrary(false)
    setSideOpen(false)
    stick.current = true
    setCourse(null)
    try {
      const r = await api.messages(id)
      if (activeRef.current !== id) return
      setMessages(r.messages)
      if (chatsRef.current.find((c) => c.id === id)?.kind === "tutor") {
        api.course(id).then((c) => activeRef.current === id && setCourse(c)).catch(() => {})
      }
      if (r.active_job) follow(id, r.active_job)
    } catch {
      setMessages([])
    }
  }, [follow])

  const startCourse = async (p: TutorProfile) => {
    const r = await api.newCourse(p)
    setChats((cs) => [r.chat, ...cs])
    setActiveId(r.chat.id)
    activeRef.current = r.chat.id
    setShowLibrary(false); setSideOpen(false); stick.current = true
    setMessages([r.user_message])
    setCourse({ chat_id: r.chat.id, profile: p, syllabus: null, module: 0 })
    follow(r.chat.id, r.job_id)
    setTutorOpen(false)
  }
  const jumpModule = async (i: number) => {
    if (activeId === null) return
    try {
      setCourse(await api.jumpModule(activeId, i))
      send("Let's start this module.")
    } catch { /* busy: the panel disables jumping while the tutor writes */ }
  }

  const newChat = () => { setCourse(null); setActiveId(null); setMessages([]); setShowLibrary(false); setSideOpen(false); stick.current = true }
  const openLibrary = (chatId: number | null = null) => { setLibraryChat(chatId); setShowLibrary(true); setSideOpen(false) }

  const send = async (text: string, opts?: { fresh?: boolean }) => {
    let id = opts?.fresh ? null : activeId
    try {
      if (id === null) {
        const c = await api.newChat()
        setChats((cs) => [c, ...cs])
        setActiveId(id = c.id)
        activeRef.current = id
        setMessages([])
      }
      stick.current = true
      const r = await api.send(id, text, depth)
      setMessages((ms) => [...ms, r.user_message])
      follow(id, r.job_id)
      refreshChats()
    } catch (e) {
      setMessages((ms) => [...ms, {
        id: Date.now(), chat_id: id ?? 0, role: "assistant", ts: Date.now() / 1000,
        content: `**Couldn't send:** ${(e as Error).message}`, meta: {},
      }])
    }
  }

  const stop = async () => {
    if (activeId === null) return
    const l = live[activeId]
    if (!l) return
    const id = activeId
    // show it right away; the server confirms with a "Stopping..." status and then the final message
    setLive((all) => (all[id] ? { ...all, [id]: { ...all[id], view: { ...all[id].view, stopping: true, status: "Stopping..." } } } : all))
    try { await api.cancel(l.jobId) } catch { /* job may have just finished */ }
  }

  const attach = async (file: File) => {
    const idx = attachments.length
    setAttachments((a) => [...a, { name: file.name, status: "importing" }])
    try {
      const r = await api.importList(file.name, await file.text())
      setAttachments((a) => a.map((x, i) => (i === idx ? { ...x, status: "done", note: `${r.added} added to "${r.topic}"` } : x)))
      refreshStatus()
    } catch (e) {
      setAttachments((a) => a.map((x, i) => (i === idx ? { ...x, status: "error", note: (e as Error).message } : x)))
    }
  }

  const rename = async (id: number, title: string) => {
    try { const c = await api.renameChat(id, title); setChats((cs) => cs.map((x) => (x.id === id ? { ...x, title: c.title } : x))) } catch { /* ignore */ }
  }
  const pin = async (id: number, pinned: boolean) => { await api.pinChat(id, pinned); refreshChats() }
  const remove = async (id: number) => {
    await api.deleteChat(id)
    setChats((cs) => cs.filter((c) => c.id !== id))
    if (activeId === id) newChat()
  }

  const activeLive = activeId !== null ? live[activeId] : undefined
  const busy = !!activeLive
  const activeChat = chats.find((c) => c.id === activeId)
  const busyIds = useMemo(() => new Set(Object.keys(live).map(Number)), [live])
  const view: View = showLibrary ? { kind: "library" } : { kind: "chat", id: activeId }
  const showHero = activeId === null || (messages.length === 0 && !activeLive)

  // keep the thread pinned to the bottom while content streams, unless the user scrolled up
  useEffect(() => {
    const el = threadRef.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [messages, activeLive?.view])

  const crumb = showLibrary ? "Library" : activeChat ? activeChat.title : "New chat"
  const sidebar = (extra?: string) => (
    <AppSidebar
      className={extra}
      chats={chats} view={view} busyIds={busyIds} status={status} profileName={profileName}
      onOpenChat={openChat} onNewChat={newChat} onNewCourse={() => { setTutorOpen(true); setSideOpen(false) }} onLibrary={() => openLibrary()} onSearch={() => { setSearchOpen(true); setSideOpen(false) }}
      onSettings={openSettings} onRename={rename} onPin={pin} onDelete={remove}
    />
  )

  return (
    <div className="h-full flex bg-[#0A0A0B] text-foreground overflow-hidden lab-bg">
      {/* desktop: collapsible sidebar (width transition from the component's preview) */}
      <div className={cn(
        "hidden md:block h-full transition-all duration-300 ease-in-out shrink-0 overflow-hidden",
        sidebarOpen ? "w-[260px] opacity-100" : "w-0 opacity-0",
      )}>
        {sidebar()}
      </div>
      {/* mobile: drawer */}
      <div className={cn("md:hidden fixed inset-y-0 left-0 z-40 transition-transform duration-300", sideOpen ? "translate-x-0" : "-translate-x-full")}>
        {sidebar("shadow-2xl")}
      </div>
      {sideOpen && <div className="md:hidden fixed inset-0 z-30 bg-black/50" onClick={() => setSideOpen(false)} />}

      <main className="flex-1 min-w-0 flex flex-col relative">
        <TopBar
          sidebarOpen={sidebarOpen} onToggleSidebar={() => setSidebarOpen((o) => !o)} onOpenDrawer={() => setSideOpen(true)}
          profileName={profileName} crumb={crumb}
          onRenameCrumb={!showLibrary && activeChat ? (t) => rename(activeChat.id, t) : undefined}
          status={status} onSearch={() => setSearchOpen(true)} onSettings={() => openSettings()}
        />

        {offline && (
          <div className="mx-4 md:mx-6 mt-3 flex items-center gap-2 rounded-xl border border-amber-400/20 bg-amber-400/[0.06] px-3.5 py-2 text-sm text-amber-100/90">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            Can't reach the local server. Start it with <code className="font-mono text-xs bg-black/30 px-1.5 py-0.5 rounded">infocollector dashboard</code>
          </div>
        )}

        {showLibrary ? (
          <LibraryView initialChatId={libraryChat} onResearch={(topic) => { newChat(); send(`/research ${topic}`, { fresh: true }) }} />
        ) : showHero ? (
          <div className="flex-1 min-h-0 overflow-y-auto">
            <AnimatedAIChat
              variant="hero" busy={busy} stopping={activeLive?.view.stopping} statusText={activeLive?.view.status} depth={depth} onDepthChange={setDepth}
              onSend={send} onStop={stop} onAttach={attach} attachments={attachments}
              onRemoveAttachment={(i) => setAttachments((a) => a.filter((_, j) => j !== i))}
              examples={EXAMPLES}
            />
          </div>
        ) : (
          <>
            <div
              ref={threadRef}
              className="flex-1 min-h-0 overflow-y-auto"
              onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80 }}
            >
              {activeChat?.kind === "tutor" && <CoursePanel course={course} busy={busy} onJump={jumpModule} />}
              <div className="max-w-3xl mx-auto px-4 md:px-6 py-8 space-y-7">
                {messages.map((m) => (m.role === "user"
                  ? <UserMessage key={m.id} content={m.content} />
                  : <AssistantMessage key={m.id} view={viewFromMessage(m)} onOpenLibrary={() => openLibrary(activeId)} />))}
                {activeLive && <AssistantMessage view={activeLive.view} onOpenLibrary={() => openLibrary(activeId)} />}
              </div>
            </div>
            <div className="shrink-0 relative">
              <div className="absolute inset-x-0 -top-8 h-8 bg-gradient-to-t from-[#0A0A0B] to-transparent pointer-events-none" />
              {activeChat?.kind === "tutor" && course?.syllabus && <QuickReplies onSend={(t) => send(t)} disabled={busy} />}
              <AnimatedAIChat
                variant="docked" busy={busy} stopping={activeLive?.view.stopping} statusText={activeLive?.view.status} depth={depth} onDepthChange={setDepth}
                onSend={send} onStop={stop} onAttach={attach} attachments={attachments}
                onRemoveAttachment={(i) => setAttachments((a) => a.filter((_, j) => j !== i))}
              />
            </div>
          </>
        )}
      </main>

      <SearchPalette
        open={searchOpen} onClose={() => setSearchOpen(false)} chats={chats}
        onOpenChat={openChat} onNewChat={newChat} onLibrary={() => openLibrary()} onSettings={() => openSettings()}
      />
      <SettingsDialog
        open={settingsOpen} onClose={() => setSettingsOpen(false)} status={status} onChanged={refreshStatus}
        profileName={profileName} onProfileName={setProfileName} focus={settingsFocus}
        onShowRules={() => setRulesOpen(true)}
      />
      <TutorSetupDialog open={tutorOpen} onClose={() => setTutorOpen(false)} onStart={startCourse} />
      <RulesDialog
        open={rulesOpen || (status?.consent ? !status.consent.accepted : false)}
        mustAccept={status?.consent ? !status.consent.accepted : false}
        onAccept={async () => { await api.acceptRules(); await refreshStatus(); setRulesOpen(false) }}
        onClose={() => setRulesOpen(false)}
      />
    </div>
  )
}
