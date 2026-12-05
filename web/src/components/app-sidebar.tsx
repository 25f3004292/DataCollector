import { useEffect, useMemo, useRef, useState } from "react"
import {
  Check, GraduationCap, KeyRound, Library, MessageSquare, MessageSquarePlus, Pencil, Pin, PinOff, Search, Settings, Trash2, UserRound,
} from "lucide-react"
import { ProfileSwitcher, SidebarNav, type NavGroupData, type NavItemData } from "@/components/ui/dashboard-sidebar"
import { cn } from "@/lib/utils"
import type { Chat, Status } from "@/lib/api"

export type View = { kind: "chat"; id: number | null } | { kind: "library" }

interface Props {
  chats: Chat[]
  view: View
  busyIds: Set<number>
  status: Status | null
  profileName: string
  onOpenChat: (id: number) => void
  onNewChat: () => void
  onNewCourse: () => void
  onLibrary: () => void
  onSearch: () => void
  onSettings: (section?: "profile" | "keys") => void
  onRename: (id: number, title: string) => void
  onPin: (id: number, pinned: boolean) => void
  onDelete: (id: number) => void
  className?: string
}

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform)
export const MOD = isMac ? "⌘" : "Ctrl+"

function dateGroup(c: Chat): string {
  if (c.pinned) return "Pinned"
  const d = new Date(c.updated * 1000)
  const days = Math.floor((new Date(new Date().toDateString()).getTime() - new Date(d.toDateString()).getTime()) / 86400000)
  if (days <= 0) return "Today"
  if (days === 1) return "Yesterday"
  if (days < 7) return "Previous 7 days"
  if (days < 30) return "Previous 30 days"
  return "Older"
}
const ORDER = ["Pinned", "Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older"]

export function AppSidebar(p: Props) {
  const [editing, setEditing] = useState<number | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null)
  useEffect(() => {
    if (confirmDelete === null) return
    const t = setTimeout(() => setConfirmDelete(null), 3000)
    return () => clearTimeout(t)
  }, [confirmDelete])

  const keys = p.status?.keys ?? []
  const ready = keys.filter((k) => k.enabled && (k.status === "ok" || k.status === "unused")).length
  const activeId = p.view.kind === "library" ? "library" : p.view.id === null ? "new" : `chat:${p.view.id}`

  const groups = useMemo<NavGroupData[]>(() => {
    const top: NavGroupData = {
      items: [
        { id: "search", title: "Search", icon: Search, shortcut: `${MOD}K` },
        { id: "new", title: "New chat", icon: MessageSquarePlus },
        { id: "course", title: "Learn with Tutor", icon: GraduationCap, tooltip: "Turn your library into a course taught as a conversation" },
        { id: "library", title: "Library", icon: Library, badge: p.status?.store.docs ? p.status.store.docs.toLocaleString() : undefined },
      ],
    }
    const byGroup = new Map<string, Chat[]>()
    for (const c of p.chats) byGroup.set(dateGroup(c), [...(byGroup.get(dateGroup(c)) ?? []), c])
    const chatGroups: NavGroupData[] = ORDER.filter((g) => byGroup.has(g)).map((g) => ({
      heading: g,
      items: byGroup.get(g)!.map((c): NavItemData => ({
        id: `chat:${c.id}`,
        title: c.title,
        icon: c.kind === "tutor" ? GraduationCap : MessageSquare,
        tooltip: `${c.title} (double-click to rename)`,
        onDoubleClick: () => setEditing(c.id),
        indicator: p.busyIds.has(c.id)
          ? <span className="w-[16px] h-[16px] grid place-items-center shrink-0"><span className="w-1.5 h-1.5 rounded-full bg-violet-400 animate-pulse" /></span>
          : undefined,
        editor: editing === c.id
          ? <RenameInput initial={c.title} onDone={(t) => { if (t && t !== c.title) p.onRename(c.id, t); setEditing(null) }} />
          : undefined,
        actions: confirmDelete === c.id ? (
          <button
            onClick={(e) => { e.stopPropagation(); setConfirmDelete(null); p.onDelete(c.id) }}
            className="flex items-center gap-1 px-1.5 h-6 rounded-md text-[11px] text-red-300 bg-red-500/10 hover:bg-red-500/20"
          >
            <Check className="w-3 h-3" /> Delete
          </button>
        ) : (
          <>
            <RowBtn label="Rename" onClick={() => setEditing(c.id)}><Pencil className="w-3.5 h-3.5" /></RowBtn>
            <RowBtn label={c.pinned ? "Unpin" : "Pin"} onClick={() => p.onPin(c.id, !c.pinned)}>
              {c.pinned ? <PinOff className="w-3.5 h-3.5" /> : <Pin className="w-3.5 h-3.5" />}
            </RowBtn>
            <RowBtn label="Delete" danger onClick={() => setConfirmDelete(c.id)}><Trash2 className="w-3.5 h-3.5" /></RowBtn>
          </>
        ),
      })),
    }))
    if (chatGroups.length === 0) {
      chatGroups.push({
        heading: "Chats",
        items: [],
        empty: <p className="px-2.5 py-2 text-[12.5px] text-muted-foreground/60">Your saved chats will appear here.</p>,
      })
    }
    return [top, ...chatGroups]
  }, [p, editing, confirmDelete])

  const bottom: NavItemData[] = [
    { id: "keys", title: "API keys", icon: KeyRound, badge: keys.length ? `${ready}/${keys.length}` : "add" },
    { id: "settings", title: "Settings", icon: Settings, shortcut: `${MOD},` },
  ]

  const select = (id: string) => {
    if (id === "search") p.onSearch()
    else if (id === "new") p.onNewChat()
    else if (id === "course") p.onNewCourse()
    else if (id === "library") p.onLibrary()
    else if (id === "keys") p.onSettings("keys")
    else if (id === "settings") p.onSettings()
    else if (id.startsWith("chat:")) p.onOpenChat(Number(id.slice(5)))
  }

  return (
    <SidebarNav
      className={cn("bg-[#0c0c0e]", p.className)}
      activeId={activeId}
      onSelect={select}
      groups={groups}
      bottomItems={bottom}
      header={
        <ProfileSwitcher
          name={p.profileName}
          subtitle={!p.status ? "connecting..." : !p.status.provider ? "Add a Gemini API key" : keys.length
            ? `Gemini · ${ready}/${keys.length} key${keys.length > 1 ? "s" : ""} ready` : p.status.llm}
          subtitleTone={p.status && !p.status.provider ? "warn" : "muted"}
          menu={[
            { id: "profile", label: "Profile", icon: UserRound, onSelect: () => p.onSettings("profile") },
            { id: "keys", label: "Gemini API keys", icon: KeyRound, onSelect: () => p.onSettings("keys") },
            { id: "library", label: "Library", icon: Library, onSelect: p.onLibrary },
            { id: "settings", label: "Settings", icon: Settings, onSelect: () => p.onSettings() },
          ]}
          footer={p.status ? `${p.status.store.docs.toLocaleString()} documents · ${p.status.store.mb} MB on this PC` : undefined}
        />
      }
    />
  )
}

function RenameInput({ initial, onDone }: { initial: string; onDone: (t: string) => void }) {
  const ref = useRef<HTMLInputElement>(null)
  const done = useRef(false)
  useEffect(() => { ref.current?.select() }, [])
  const finish = (v: string) => { if (done.current) return; done.current = true; onDone(v.trim()) }
  return (
    <input
      ref={ref}
      defaultValue={initial}
      autoFocus
      onClick={(e) => e.stopPropagation()}
      onBlur={(e) => finish(e.target.value)}
      onKeyDown={(e) => {
        e.stopPropagation()
        if (e.key === "Enter") finish((e.target as HTMLInputElement).value)
        if (e.key === "Escape") finish(initial)
      }}
      className="flex-1 min-w-0 bg-black/40 border border-violet-400/40 rounded-md px-2 py-0.5 text-[13px] text-foreground outline-none"
      aria-label="Chat name"
      maxLength={120}
    />
  )
}

function RowBtn({ children, label, onClick, danger }: { children: React.ReactNode; label: string; onClick: () => void; danger?: boolean }) {
  return (
    <button
      type="button"
      onClick={(e) => { e.stopPropagation(); onClick() }}
      title={label}
      aria-label={label}
      className={cn("w-6 h-6 grid place-items-center rounded-md text-muted-foreground/70 hover:bg-white/[0.08]", danger ? "hover:text-red-300" : "hover:text-foreground")}
    >
      {children}
    </button>
  )
}
