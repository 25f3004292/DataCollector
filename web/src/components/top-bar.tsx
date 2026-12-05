import { useState } from "react"
import { Menu, PanelLeftClose, PanelLeftOpen, Search } from "lucide-react"
import { cn } from "@/lib/utils"
import type { Status } from "@/lib/api"
import { MOD } from "@/components/app-sidebar"

// The top bar from the dashboard-sidebar preview: collapse toggle, breadcrumb, search box, avatar.
export function TopBar({
  sidebarOpen, onToggleSidebar, onOpenDrawer, profileName, crumb, onRenameCrumb, status, onSearch, onSettings,
}: {
  sidebarOpen: boolean
  onToggleSidebar: () => void
  onOpenDrawer: () => void
  profileName: string
  crumb: string
  onRenameCrumb?: (title: string) => void
  status: Status | null
  onSearch: () => void
  onSettings: () => void
}) {
  const [renaming, setRenaming] = useState(false)
  const noKey = status && !status.provider
  return (
    <div className="h-14 border-b border-border/50 flex items-center px-3 md:px-4 justify-between gap-3 bg-card/40 backdrop-blur-xl shrink-0">
      <div className="flex items-center gap-2 md:gap-3 min-w-0">
        <button
          onClick={onOpenDrawer}
          className="md:hidden p-1.5 rounded-md text-muted-foreground hover:bg-white/5 hover:text-foreground transition-colors"
          aria-label="Open sidebar"
        >
          <Menu className="w-[18px] h-[18px]" strokeWidth={1.5} />
        </button>
        <button
          onClick={onToggleSidebar}
          className="hidden md:block p-1.5 rounded-md text-muted-foreground hover:bg-black/5 dark:hover:bg-white/5 hover:text-foreground transition-colors"
          aria-label={sidebarOpen ? "Collapse sidebar" : "Expand sidebar"}
          title={sidebarOpen ? "Collapse sidebar" : "Expand sidebar"}
        >
          {sidebarOpen ? <PanelLeftClose className="w-[18px] h-[18px]" strokeWidth={1.5} /> : <PanelLeftOpen className="w-[18px] h-[18px]" strokeWidth={1.5} />}
        </button>
        <div className="flex items-center gap-2 text-sm text-muted-foreground min-w-0">
          <span className="truncate hidden sm:inline">{profileName}</span>
          <span className="hidden sm:inline">/</span>
          {renaming && onRenameCrumb ? (
            <input
              autoFocus
              defaultValue={crumb}
              onBlur={(e) => { const t = e.target.value.trim(); if (t && t !== crumb) onRenameCrumb(t); setRenaming(false) }}
              onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); if (e.key === "Escape") setRenaming(false) }}
              className="min-w-0 w-64 bg-white/[0.04] border border-violet-400/40 rounded-md px-2 py-0.5 text-sm text-foreground outline-none"
              aria-label="Chat name"
              maxLength={120}
            />
          ) : (
            <span
              className={cn("font-medium text-foreground truncate", onRenameCrumb && "cursor-text rounded px-1 -mx-1 hover:bg-white/[0.05]")}
              onClick={() => onRenameCrumb && setRenaming(true)}
              title={onRenameCrumb ? "Click to rename" : undefined}
            >
              {crumb}
            </span>
          )}
        </div>
      </div>

      <div className="flex items-center gap-2 md:gap-3 shrink-0">
        <button
          onClick={onSearch}
          className="w-64 h-8 bg-black/5 dark:bg-white/5 rounded-md hidden lg:flex items-center gap-2 px-2.5 text-[13px] text-muted-foreground/70 hover:bg-white/[0.07] transition-colors"
        >
          <Search className="w-3.5 h-3.5" strokeWidth={1.5} />
          <span className="flex-1 text-left">Search chats & library...</span>
          <kbd className="text-[10px] font-mono border border-border/50 rounded px-1.5 py-0.5 text-muted-foreground/60">{MOD}K</kbd>
        </button>
        <button onClick={onSearch} className="lg:hidden p-1.5 rounded-md text-muted-foreground hover:bg-white/5 hover:text-foreground" aria-label="Search">
          <Search className="w-[18px] h-[18px]" strokeWidth={1.5} />
        </button>
        <button
          onClick={onSettings}
          className={cn(
            "hidden sm:block text-[11.5px] rounded-full border px-2.5 py-1 whitespace-nowrap transition-colors",
            noKey ? "border-amber-400/30 text-amber-200/90 bg-amber-400/[0.06] hover:bg-amber-400/10" : "border-border text-muted-foreground hover:text-foreground",
          )}
          title={status?.llm}
        >
          {!status ? "connecting..." : noKey ? "Add a Gemini key" : status.provider === "gemini" ? status.gemini_model : "Claude"}
        </button>
        <button
          onClick={onSettings}
          className="w-8 h-8 bg-primary/10 rounded-full border border-primary/20 grid place-items-center text-[12px] font-semibold text-violet-200 hover:bg-primary/20 transition-colors"
          aria-label="Profile and settings"
          title="Profile and settings"
        >
          {(profileName.trim().charAt(0) || "?").toUpperCase()}
        </button>
      </div>
    </div>
  )
}
