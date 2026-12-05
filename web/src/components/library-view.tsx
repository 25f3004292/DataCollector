import { useEffect, useState } from "react"
import { FolderOpen, Library as LibraryIcon } from "lucide-react"
import { CatalogView } from "@/components/catalog-view"
import { DocumentsView } from "@/components/documents-view"
import { cn } from "@/lib/utils"

// Library page: cards + list in the style of the dashboard-sidebar preview's content area.
type Tab = "documents" | "catalog"

export function LibraryView({ onResearch, initialChatId }: { onResearch: (topic: string) => void; initialChatId?: number | null }) {
  const [tab, setTab] = useState<Tab>(() => (localStorage.getItem("ic-library-tab") as Tab) || "documents")
  useEffect(() => { localStorage.setItem("ic-library-tab", tab) }, [tab])
  return (
    <div className="flex-1 min-h-0 overflow-y-auto">
      <div className="p-6 md:p-8 max-w-6xl mx-auto">
        <div className="flex flex-wrap items-end justify-between gap-4 mb-6">
          <div>
            <h1 className="text-xl font-medium text-foreground tracking-tight flex items-center gap-2">
              <LibraryIcon className="w-5 h-5 text-violet-300" strokeWidth={1.5} /> Library
            </h1>
            <p className="text-[13px] text-muted-foreground mt-1">
              {tab === "documents"
                ? "Paper PDFs and course materials downloaded in Standard and Deep mode, in a folder per chat."
                : "Every paper and course you have: shelves by topic, your own shelves, reading status and notes."}
            </p>
          </div>
          <div className="flex items-center rounded-lg bg-white/5 p-1" role="tablist" aria-label="Library views">
            {([["documents", "Documents", FolderOpen], ["catalog", "Catalog", LibraryIcon]] as const).map(([id, label, I]) => (
              <button key={id} role="tab" aria-selected={tab === id} onClick={() => setTab(id)}
                className={cn("h-8 px-3.5 rounded-md text-[13px] flex items-center gap-1.5 transition-colors",
                  tab === id ? "bg-white/10 text-foreground" : "text-muted-foreground hover:text-foreground")}>
                <I className="w-3.5 h-3.5" strokeWidth={1.5} /> {label}
              </button>
            ))}
          </div>
        </div>
        {tab === "documents" ? <DocumentsView initialChatId={initialChatId} /> : <CatalogView onResearch={onResearch} />}
      </div>
    </div>
  )
}
