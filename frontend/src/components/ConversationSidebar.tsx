"use client";

import { useEffect, useRef } from "react";
import {
  Brain,
  Landmark,
  LogOut,
  MessageSquare,
  Plus,
  Trash2,
  X,
} from "lucide-react";
import type { Conversation } from "@/types/bank";

interface Props {
  userEmail: string;
  conversations: Conversation[];
  activeId: string | null;
  mobileOpen: boolean;
  onClose: () => void;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onSignOut: () => void;
}

export function ConversationSidebar({
  userEmail,
  conversations,
  activeId,
  mobileOpen,
  onClose,
  onSelect,
  onNew,
  onDelete,
  onSignOut,
}: Props) {
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (mobileOpen) closeButtonRef.current?.focus();
  }, [mobileOpen]);

  const activeConversation = conversations.find((c) => c.id === activeId);

  return (
    <aside
      id="conversation-sidebar"
      aria-label="Conversaciones"
      className={`fixed inset-y-0 left-0 z-40 w-80 max-w-[90vw] shrink-0 flex-col border-r border-slate-800/80 bg-[#0b101d] md:static md:flex md:max-w-none ${mobileOpen ? "flex" : "hidden"}`}
    >
      <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-4">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400">
            <Landmark className="h-5 w-5" />
          </div>
          <div>
            <div className="text-sm font-semibold text-white">BankRadar AI</div>
            <div className="text-[11px] text-slate-400">Realtime + LangGraph</div>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onNew}
            aria-label="Nueva consulta"
            title="Nueva consulta"
            className="flex h-11 w-11 items-center justify-center rounded-lg border border-slate-700 bg-slate-900 text-slate-200 hover:border-emerald-500/50 hover:text-emerald-300 md:h-8 md:w-8"
          >
            <Plus className="h-4 w-4" />
          </button>
          <button
            type="button"
            ref={closeButtonRef}
            onClick={onClose}
            aria-label="Ocultar conversaciones"
            className="flex h-11 w-11 items-center justify-center rounded-lg text-slate-200 hover:bg-slate-800 md:hidden"
          >
            <X className="h-5 w-5" />
          </button>
        </div>
      </div>

      {/* Lista de conversaciones */}
      <div className="flex-1 overflow-y-auto p-3">
        <div className="mb-2 px-2 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
          Conversaciones
        </div>
        {conversations.length === 0 ? (
          <p className="px-2 py-4 text-xs text-slate-500">
            Envía tu primera pregunta bancaria para crear una conversación con
            memoria larga.
          </p>
        ) : (
          <div className="space-y-1">
            {conversations.map((conv) => {
              const active = conv.id === activeId;
              return (
                <div
                  key={conv.id}
                  className={`group flex items-center justify-between rounded-xl text-xs transition ${
                    active
                      ? "bg-emerald-500/15 text-emerald-200 ring-1 ring-emerald-500/30"
                      : "text-slate-300 hover:bg-slate-800/60"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelect(conv.id)}
                    aria-current={active ? "true" : undefined}
                    className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-xl px-3 py-2.5 text-left md:min-h-0"
                  >
                    <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-70" />
                    <span className="truncate font-medium">{conv.title}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => onDelete(conv.id)}
                    className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl transition hover:text-rose-400 md:h-8 md:w-8 md:opacity-0 md:focus-visible:opacity-100 md:group-hover:opacity-100"
                    aria-label={`Eliminar conversación ${conv.title}`}
                    title="Eliminar conversación"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Visor de Memoria Persistente Larga (`summary` en Redis + Supabase) */}
      <div className="border-t border-slate-800/80 bg-slate-900/40 p-4">
        <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-emerald-400">
          <Brain className="h-3.5 w-3.5" />
          Memoria Larga (Redis summary)
        </div>
        <p className="max-h-28 overflow-y-auto text-xs leading-relaxed text-slate-400">
          {activeConversation?.summary
            ? activeConversation.summary
            : "Aún sin resumen acumulado. Al completar tu primera consulta se guardará aquí el contexto persistente."}
        </p>
      </div>

      {/* Usuario autenticado por Magic Link */}
      <div className="flex items-center justify-between border-t border-slate-800/80 px-4 py-3 text-xs">
        <div className="min-w-0">
          <div className="truncate font-medium text-slate-200">{userEmail}</div>
          <div className="text-[10px] text-slate-500">Sesión Magic Link</div>
        </div>
        <button
          type="button"
          onClick={onSignOut}
          className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
          title="Cerrar sesión"
        >
          <LogOut className="h-4 w-4" />
        </button>
      </div>
    </aside>
  );
}
