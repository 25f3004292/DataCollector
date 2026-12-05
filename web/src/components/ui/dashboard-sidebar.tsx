// Adapted from the dashboard-sidebar component you provided. Same structure and styling (switcher at the top,
// grouped nav with headings, nested items with the animated expand, hover shortcuts, badges, bottom items),
// but data-driven instead of mock data:
//   - groups / bottomItems come from props
//   - the workspace switcher became a profile switcher (your name + key status, with a menu)
//   - items can carry hover actions (rename / pin / delete for chats), an inline editor, and an indicator dot

import React, { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";

export type NavItemData = {
  id: string;
  title: string;
  icon: React.ElementType;
  badge?: number | string;
  shortcut?: string;
  children?: NavItemData[];
  defaultOpen?: boolean;
  /** shown on hover (and while active), e.g. rename / pin / delete buttons */
  actions?: React.ReactNode;
  /** replaces the title, e.g. an inline rename input */
  editor?: React.ReactNode;
  /** small status dot instead of the icon, e.g. "working" */
  indicator?: React.ReactNode;
  tooltip?: string;
  onDoubleClick?: () => void;
};

export type NavGroupData = {
  heading?: string;
  headingAction?: React.ReactNode;
  items: NavItemData[];
  empty?: React.ReactNode;
};

export type ProfileMenuItem = { id: string; label: string; icon?: React.ElementType; onSelect: () => void; danger?: boolean };

export function ProfileSwitcher({
  name, subtitle, subtitleTone = "muted", menu = [], footer,
}: {
  name: string;
  subtitle: string;
  subtitleTone?: "muted" | "warn";
  menu?: ProfileMenuItem[];
  footer?: React.ReactNode;
}) {
  const [isOpen, setIsOpen] = useState(false);
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setIsOpen(!isOpen)}
        aria-expanded={isOpen}
        aria-haspopup="menu"
        className="w-full flex items-center justify-between px-2 py-2 mb-2 rounded-lg hover:bg-black/5 dark:hover:bg-white/5 cursor-pointer transition-colors select-none group text-left"
      >
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-8 h-8 rounded-[6px] bg-primary text-primary-foreground flex items-center justify-center font-semibold text-[13px] shadow-sm shrink-0">
            {(name.trim().charAt(0) || "?").toUpperCase()}
          </div>
          <div className="flex flex-col overflow-hidden">
            <span className="text-[13px] font-medium leading-none mb-1 text-foreground truncate max-w-[150px]">{name}</span>
            <span className={cn("text-[11px] leading-none truncate max-w-[150px]", subtitleTone === "warn" ? "text-amber-300/90" : "text-muted-foreground")}>
              {subtitle}
            </span>
          </div>
        </div>
        <ChevronDown className={cn("w-4 h-4 text-muted-foreground/50 group-hover:text-foreground/70 transition-all shrink-0", isOpen && "rotate-180")} strokeWidth={1.5} />
      </button>

      {isOpen && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setIsOpen(false)} />
          <div role="menu" className="absolute top-[52px] left-0 w-full bg-card border border-border/50 rounded-lg shadow-xl z-50 py-1 flex flex-col gap-0.5 animate-in fade-in zoom-in-95 duration-100">
            {menu.map((m) => (
              <button
                key={m.id}
                type="button"
                role="menuitem"
                onClick={() => { m.onSelect(); setIsOpen(false); }}
                className={cn(
                  "px-3 py-2 mx-1 text-[13px] rounded-md cursor-pointer transition-colors flex items-center gap-2.5 text-left",
                  m.danger ? "text-red-300/90 hover:bg-red-500/10" : "text-foreground/80 hover:bg-black/5 dark:hover:bg-white/5",
                )}
              >
                {m.icon && <m.icon className="w-[15px] h-[15px] text-muted-foreground" strokeWidth={1.5} />}
                {m.label}
              </button>
            ))}
            {footer && (
              <>
                <div className="h-px bg-border/50 my-1 mx-2" />
                <div className="px-3 py-1.5 mx-1 text-[11.5px] text-muted-foreground">{footer}</div>
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}

export function NavItem({
  item, activeId, onSelect, level = 0,
}: {
  item: NavItemData;
  activeId: string;
  onSelect: (id: string) => void;
  level?: number;
}) {
  const isActive = activeId === item.id;
  const hasChildren = !!item.children?.length;
  const [isOpen, setIsOpen] = useState(!!item.defaultOpen);

  const handleClick = () => {
    if (item.editor) return;
    if (hasChildren) setIsOpen(!isOpen);
    else onSelect(item.id);
  };

  return (
    <div className="flex flex-col w-full">
      <div
        role="button"
        tabIndex={0}
        aria-current={isActive ? "page" : undefined}
        aria-expanded={hasChildren ? isOpen : undefined}
        title={item.tooltip}
        className={cn(
          "group flex items-center justify-between gap-2 px-2.5 py-[7px] rounded-[6px] cursor-pointer transition-all duration-200 select-none outline-none focus-visible:ring-1 focus-visible:ring-ring",
          isActive
            ? "bg-black/5 dark:bg-white/10 text-foreground font-medium"
            : "text-muted-foreground hover:bg-black/5 dark:hover:bg-white/5 hover:text-foreground/90",
        )}
        style={{ paddingLeft: `${level * 12 + 10}px` }}
        onClick={handleClick}
        onDoubleClick={item.onDoubleClick}
        onKeyDown={(e) => {
          if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) { e.preventDefault(); handleClick(); }
        }}
      >
        <div className="flex items-center gap-2.5 min-w-0 flex-1">
          {item.indicator ?? (
            <item.icon
              className={cn("w-[16px] h-[16px] shrink-0 transition-colors", isActive ? "text-foreground" : "text-muted-foreground/70 group-hover:text-foreground/70")}
              strokeWidth={1.5}
            />
          )}
          {item.editor ?? <span className="text-[13px] tracking-wide truncate">{item.title}</span>}
        </div>

        {!item.editor && (
          <div className="flex items-center gap-2 shrink-0">
            {item.shortcut && (
              <kbd className="hidden group-hover:inline-flex items-center justify-center h-5 px-1.5 text-[10px] font-medium font-mono text-muted-foreground/60 bg-background/50 border border-border/50 rounded-[4px] shadow-xs">
                {item.shortcut}
              </kbd>
            )}
            {item.badge !== undefined && item.badge !== "" && (
              <span className="flex items-center justify-center min-w-[20px] h-5 px-1.5 text-[10px] font-medium rounded-full bg-primary/10 text-primary">
                {item.badge}
              </span>
            )}
            {item.actions && (
              <div className={cn("items-center -mr-1", isActive ? "flex" : "hidden group-hover:flex group-focus-within:flex")}>
                {item.actions}
              </div>
            )}
            {hasChildren && (
              <ChevronRight className={cn("w-3.5 h-3.5 text-muted-foreground/50 transition-transform duration-200", isOpen && "rotate-90")} strokeWidth={2} />
            )}
          </div>
        )}
      </div>

      {hasChildren && (
        <div className={cn("grid transition-[grid-template-rows,opacity] duration-300 ease-in-out", isOpen ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0")}>
          <div className="overflow-hidden min-h-0 relative flex flex-col gap-0.5 mt-0.5">
            <div className="absolute top-0 bottom-0 border-l border-black/5 dark:border-white/5" style={{ left: `${level * 12 + 17.5}px` }} />
            {item.children!.map((child) => (
              <NavItem key={child.id} item={child} activeId={activeId} onSelect={onSelect} level={level + 1} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function SidebarNav({
  className = "", activeId, onSelect, groups, bottomItems = [], header, footer,
}: {
  className?: string;
  activeId: string;
  onSelect: (id: string) => void;
  groups: NavGroupData[];
  bottomItems?: NavItemData[];
  header?: React.ReactNode;
  footer?: React.ReactNode;
}) {
  return (
    <div className={cn("flex flex-col w-[260px] h-full bg-card/50 border-r border-border/50 p-3 font-sans", className)}>
      {header}

      <div className="flex-1 overflow-y-auto [&::-webkit-scrollbar]:hidden [-ms-overflow-style:none] [scrollbar-width:none] flex flex-col gap-4 mt-2">
        {groups.map((group, idx) => (
          <div key={group.heading ?? idx} className="flex flex-col gap-0.5">
            {group.heading && (
              <div className="flex items-center justify-between px-2.5 mb-1">
                <span className="text-[11px] font-semibold tracking-wider text-muted-foreground/50 uppercase">{group.heading}</span>
                {group.headingAction}
              </div>
            )}
            {group.items.length === 0 && group.empty}
            {group.items.map((item) => (
              <NavItem key={item.id} item={item} activeId={activeId} onSelect={onSelect} />
            ))}
          </div>
        ))}
      </div>

      {(bottomItems.length > 0 || footer) && (
        <div className="mt-auto pt-4 border-t border-border/50 flex flex-col gap-0.5">
          {footer}
          {bottomItems.map((item) => (
            <NavItem key={item.id} item={item} activeId={activeId} onSelect={onSelect} />
          ))}
        </div>
      )}
    </div>
  );
}
