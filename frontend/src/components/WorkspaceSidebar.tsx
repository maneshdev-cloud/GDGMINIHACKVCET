import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  ChevronDown,
  ChevronRight,
  FileText,
  Lock,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  X,
} from "lucide-react";
import { VeriDeskCrest } from "./ui/BrandMark.tsx";
import type { LegalTab } from "./LegalModal.tsx";

export interface WorkspaceNavChild {
  id: string;
  label: string;
  icon: ReactNode;
}

export interface WorkspaceNavItem {
  id: string;
  label: string;
  icon: ReactNode;
  badge?: string;
  badgeTone?: "live" | "amber";
  children?: WorkspaceNavChild[];
}

export interface WorkspaceNavGroup {
  label: string;
  items: WorkspaceNavItem[];
}

interface WorkspaceSidebarProps {
  groups: WorkspaceNavGroup[];
  activeId: string;
  statusLabel: string;
  statusToneClass: string;
  onNavigate: (id: string) => void;
  onOpenLegal: (tab: LegalTab) => void;
}

export function WorkspaceSidebar({
  groups,
  activeId,
  statusLabel,
  statusToneClass,
  onNavigate,
  onOpenLegal,
}: WorkspaceSidebarProps) {
  // Default collapsed on medium tablet viewports (768-1140px) so the workspace has generous breathing room.
  const [collapsed, setCollapsed] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 768 && window.innerWidth <= 1140 : false,
  );
  const [query, setQuery] = useState("");
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});

  useEffect(() => {
    const onResize = () => {
      if (window.innerWidth >= 768 && window.innerWidth <= 1140) {
        setCollapsed(true);
      }
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const filteredGroups = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return groups;
    return groups
      .map((group) => ({
        ...group,
        items: group.items
          .map((item) => {
            const matchesSelf = item.label.toLowerCase().includes(q);
            const matchingChildren = item.children?.filter((c) => c.label.toLowerCase().includes(q));
            if (matchesSelf) return item;
            if (matchingChildren && matchingChildren.length > 0) {
              return { ...item, children: matchingChildren };
            }
            return null;
          })
          .filter((x): x is WorkspaceNavItem => x !== null),
      }))
      .filter((g) => g.items.length > 0);
  }, [groups, query]);

  const toggleExpand = (id: string) => {
    setOpenGroups((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <aside
      className="studio-rail"
      data-collapsed={collapsed ? "true" : "false"}
      aria-label="Primary workspace navigation"
    >
      <div className="studio-rail-inner">
        <div className="rail-head">
          <div className="rail-brand" title={collapsed ? "VeriDesk · Apex Care Clinic" : undefined}>
            <span className="rail-crest-box">
              <VeriDeskCrest size={20} />
            </span>
            {!collapsed && (
              <div className="rail-brand-copy">
                <span className="rail-brand-name">VeriDesk</span>
                <span className="rail-brand-sub">
                  <span
                    style={{
                      display: "inline-block",
                      width: 6,
                      height: 6,
                      borderRadius: 999,
                      marginRight: 5,
                      background:
                        statusToneClass === "green"
                          ? "#34d399"
                          : statusToneClass === "amber"
                            ? "#fbbf24"
                            : "#64748b",
                      verticalAlign: "middle",
                    }}
                    aria-hidden="true"
                  />
                  {statusLabel}
                </span>
              </div>
            )}
          </div>

          <button
            type="button"
            className="rail-collapse-btn"
            onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <PanelLeftOpen size={16} aria-hidden="true" /> : <PanelLeftClose size={16} aria-hidden="true" />}
          </button>
        </div>

        {!collapsed && (
          <div className="rail-search-wrap">
            <Search size={14} color="#8a96a8" style={{ flexShrink: 0 }} aria-hidden="true" />
            <input
              type="search"
              className="rail-search-input"
              placeholder="Jump to view…"
              aria-label="Filter navigation"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query && (
              <button
                type="button"
                className="rail-collapse-btn"
                style={{ width: 22, height: 22 }}
                onClick={() => setQuery("")}
                aria-label="Clear filter"
              >
                <X size={12} aria-hidden="true" />
              </button>
            )}
          </div>
        )}

        <nav className="rail-nav-scroll" aria-label="Sections">
          {filteredGroups.map((group) => (
            <div key={group.label}>
              {!collapsed && <div className="rail-group-label">{group.label}</div>}
              <div className="rail-nav-list">
                {group.items.map((item) => {
                  const hasChildren = Boolean(item.children && item.children.length > 0);
                  const childActive = Boolean(item.children?.some((c) => c.id === activeId));
                  const isActive = activeId === item.id || (collapsed && childActive);
                  const isOpen = Boolean(query.trim()) || Boolean(openGroups[item.id]) || childActive;

                  return (
                    <div key={item.id} style={{ width: "100%" }}>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: collapsed ? "center" : undefined,
                          gap: collapsed ? 0 : 2,
                          width: "100%",
                        }}
                      >
                        <button
                          type="button"
                          className="rail-item"
                          data-active={isActive ? "true" : "false"}
                          onClick={() => onNavigate(item.id)}
                          title={collapsed ? item.label : undefined}
                          aria-label={item.label}
                        >
                          <span style={{ display: "inline-flex", flexShrink: 0 }} aria-hidden="true">
                            {item.icon}
                          </span>
                          {!collapsed && (
                            <span
                              style={{
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                                whiteSpace: "nowrap",
                              }}
                            >
                              {item.label}
                            </span>
                          )}
                          {!collapsed && item.badge && (
                            <span className={`rail-badge ${item.badgeTone ?? ""}`}>{item.badge}</span>
                          )}
                        </button>

                        {!collapsed && hasChildren && (
                          <button
                            type="button"
                            className="rail-collapse-btn"
                            onClick={() => toggleExpand(item.id)}
                            aria-expanded={isOpen}
                            aria-label={`${isOpen ? "Collapse" : "Expand"} ${item.label}`}
                          >
                            {isOpen ? (
                              <ChevronDown size={14} aria-hidden="true" />
                            ) : (
                              <ChevronRight size={14} aria-hidden="true" />
                            )}
                          </button>
                        )}
                      </div>

                      {!collapsed && hasChildren && isOpen && (
                        <div className="rail-sublist">
                          {item.children!.map((child) => (
                            <button
                              key={child.id}
                              type="button"
                              className="rail-subitem"
                              data-active={activeId === child.id ? "true" : "false"}
                              onClick={() => onNavigate(child.id)}
                            >
                              <span style={{ display: "inline-flex", flexShrink: 0 }} aria-hidden="true">
                                {child.icon}
                              </span>
                              <span
                                style={{
                                  overflow: "hidden",
                                  textOverflow: "ellipsis",
                                  whiteSpace: "nowrap",
                                }}
                              >
                                {child.label}
                              </span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>

        <div className="rail-footer">
          <button
            type="button"
            className="rail-item"
            onClick={() => onOpenLegal("terms")}
            title={collapsed ? "Terms & Conditions" : undefined}
            aria-label="Terms & Conditions"
          >
            <FileText size={16} style={{ flexShrink: 0 }} aria-hidden="true" />
            {!collapsed && <span>Terms &amp; Conditions</span>}
          </button>
          <button
            type="button"
            className="rail-item"
            onClick={() => onOpenLegal("privacy")}
            title={collapsed ? "Privacy Policy" : undefined}
            aria-label="Privacy Policy"
          >
            <Lock size={16} style={{ flexShrink: 0 }} aria-hidden="true" />
            {!collapsed && <span>Privacy Policy</span>}
          </button>
        </div>
      </div>
    </aside>
  );
}
