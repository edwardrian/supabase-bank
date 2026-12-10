"use client";

import {
  Brain,
  Landmark,
  LogOut,
  MessageSquare,
  Plus,
  Trash2,
} from "lucide-react";
import type { Conversation } from "@/types/bank";

interface Props {
  userEmail: string;
  conversations: Conversation[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onSignOut: () => void;
}

export function ConversationSidebar({
  userEmail,
  conversations,
  activeId,
  onSelect,
  onNew,
  onDelete,
  onSignOut,
}: Props) {
  const activeConversation = conversations.find((c) => c.id === activeId);

  return (
    <aside className="flex h-screen w-80 shrink-0 flex-col border-r border-slate-800/80 bg-[#0b101d]">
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
        <button
          type="button"
          onClick={onNew}
          title="Nueva consulta"
          className="flex h-8 w-8 items-center justify-center rounded-lg border border-slate-700 bg-slate-900 text-slate-200 hover:border-emerald-500/50 hover:text-emerald-300"
        >
          <Plus className="h-4 w-4" />
        </button>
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
                  onClick={() => onSelect(conv.id)}
                  className={`group flex cursor-pointer items-center justify-between rounded-xl px-3 py-2.5 text-xs transition ${
                    active
                      ? "bg-emerald-500/15 text-emerald-200 ring-1 ring-emerald-500/30"
                      : "text-slate-300 hover:bg-slate-800/60"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-70" />
                    <span className="truncate font-medium">{conv.title}</span>
                  </div>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onDelete(conv.id);
                    }}
                    className="opacity-0 transition hover:text-rose-400 group-hover:opacity-100"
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
