"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import {
  Loader2,
  Radio,
  Send,
  Sparkles,
  AlertCircle,
  Globe,
  Menu,
  Minus,
  Plus,
} from "lucide-react";

import { BankComparisonCard } from "@/components/BankComparisonCard";
import { ConversationSidebar } from "@/components/ConversationSidebar";
import { FeedbackBar } from "@/components/FeedbackBar";
import { MagicLinkLogin } from "@/components/MagicLinkLogin";
import { MarkdownText } from "@/components/MarkdownText";
import { RealtimeProgress } from "@/components/RealtimeProgress";
import {
  createConversation,
  deleteConversation,
  sendChatQuery,
} from "@/lib/api";
import { getSupabaseBrowserClient, isSupabaseConfigured } from "@/lib/supabase";
import type {
  ChatMessage,
  Conversation,
  MessageFeedback,
  ScrapedPage,
} from "@/types/bank";

const SAMPLE_PROMPTS = [
  "¿Dónde puedo sacar el crédito más barato para sacar un carro en Perú?",
  "Compara tasas de crédito hipotecario a 20 años entre los principales bancos",
  "Busco un préstamo personal de S/ 15,000 a 24 meses con menor TCEA",
];

export default function HomePage() {
  const [configured, setConfigured] = useState(true);
  const [authLoading, setAuthLoading] = useState(true);
  const [session, setSession] = useState<Session | null>(null);

  const [showChats, setShowChats] = useState(false);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(
    null
  );
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [scrapedByMessage, setScrapedByMessage] = useState<
    Record<string, ScrapedPage[]>
  >({});
  const [feedbackByMessage, setFeedbackByMessage] = useState<
    Record<string, MessageFeedback>
  >({});

  const [question, setQuestion] = useState("");
  const [maxPages, setMaxPages] = useState(10);
  const [sending, setSending] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [realtimeConnected, setRealtimeConnected] = useState(false);

  const openChatsRef = useRef<HTMLButtonElement>(null);

  function closeChats() {
    setShowChats(false);
    openChatsRef.current?.focus();
  }

  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  // 1. Verificar configuración y sesión Magic Link de Supabase Auth
  useEffect(() => {
    if (!isSupabaseConfigured()) {
      setConfigured(false);
      setAuthLoading(false);
      return;
    }

    const supabase = getSupabaseBrowserClient();
    supabase.auth.getSession().then(({ data }) => {
      setSession(data.session ?? null);
      setAuthLoading(false);
    });

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      setSession(nextSession);
    });

    return () => subscription.unsubscribe();
  }, []);

  // 2. Cargar conversaciones iniciales (SELECT con Publishable Key + RLS)
  const loadConversations = useCallback(async () => {
    if (!session) return;
    const supabase = getSupabaseBrowserClient();
    const { data, error } = await supabase
      .from("conversations")
      .select("*")
      .order("updated_at", { ascending: false });

    if (!error && data) {
      const list = data as Conversation[];
      setConversations(list);
      setActiveConversationId((prev) =>
        prev && list.some((c) => c.id === prev) ? prev : list[0]?.id ?? null
      );
    }
  }, [session]);

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  // 3. Cargar mensajes, páginas scrapeadas y feedback de la conversación activa
  const loadConversationDetails = useCallback(
    async (convId: string) => {
      if (!session) return;
      const supabase = getSupabaseBrowserClient();

      const { data: msgRows } = await supabase
        .from("messages")
        .select("*")
        .eq("conversation_id", convId)
        .order("created_at", { ascending: true });

      const typedMsgs = (msgRows || []) as ChatMessage[];
      setMessages(typedMsgs);

      const messageIds = typedMsgs.map((m) => m.id);
      if (messageIds.length === 0) {
        setScrapedByMessage({});
        setFeedbackByMessage({});
        return;
      }

      const [{ data: pageRows }, { data: fbRows }] = await Promise.all([
        supabase
          .from("scraped_pages")
          .select("id,message_id,user_id,url,bank_name,scrape_status,error_message,scraped_at")
          .in("message_id", messageIds),
        supabase
          .from("message_feedback")
          .select("id,message_id,user_id,score,comment")
          .in("message_id", messageIds),
      ]);

      const pagesMap: Record<string, ScrapedPage[]> = {};
      for (const row of (pageRows || []) as ScrapedPage[]) {
        pagesMap[row.message_id] = [...(pagesMap[row.message_id] || []), row];
      }
      setScrapedByMessage(pagesMap);

      const fbMap: Record<string, MessageFeedback> = {};
      for (const row of (fbRows || []) as MessageFeedback[]) {
        fbMap[row.message_id] = row;
      }
      setFeedbackByMessage(fbMap);
    },
    [session]
  );

  useEffect(() => {
    if (activeConversationId) {
      loadConversationDetails(activeConversationId);
    } else {
      setMessages([]);
      setScrapedByMessage({});
      setFeedbackByMessage({});
    }
  }, [activeConversationId, loadConversationDetails]);

  // 4. Suscripción en vivo a Supabase Realtime (Publishable Key + RLS por usuario)
  useEffect(() => {
    if (!session) return;
    const supabase = getSupabaseBrowserClient();
    const userId = session.user.id;

    const channel = supabase
      .channel(`bank-realtime-${userId}`)
      .on(
        "postgres_changes",
        {
          event: "*",
          schema: "public",
          table: "conversations",
          filter: `user_id=eq.${userId}`,
        },
        (payload) => {
          if (payload.eventType === "INSERT") {
            const added = payload.new as Conversation;
            setConversations((prev) =>
              prev.some((c) => c.id === added.id) ? prev : [added, ...prev]
            );
          } else if (payload.eventType === "UPDATE") {
            const updated = payload.new as Conversation;
            setConversations((prev) =>
              prev.map((c) => (c.id === updated.id ? updated : c))
            );
          } else if (payload.eventType === "DELETE") {
            const removed = payload.old as { id: string };
            setConversations((prev) => prev.filter((c) => c.id !== removed.id));
          }
        }
      )
      .on(
        "postgres_changes",
        {
          event: "*",
          schema: "public",
          table: "messages",
          filter: `user_id=eq.${userId}`,
        },
        (payload) => {
          const row = payload.new as ChatMessage;
          if (!row || row.conversation_id !== activeConversationId) return;

          setMessages((prev) => {
            const exists = prev.some((m) => m.id === row.id);
            if (exists) {
              return prev.map((m) => (m.id === row.id ? row : m));
            }
            return [...prev, row];
          });
        }
      )
      .on(
        "postgres_changes",
        {
          event: "INSERT",
          schema: "public",
          table: "scraped_pages",
          filter: `user_id=eq.${userId}`,
        },
        (payload) => {
          const page = payload.new as ScrapedPage;
          setScrapedByMessage((prev) => {
            const current = prev[page.message_id] || [];
            if (current.some((p) => p.id === page.id)) return prev;
            return {
              ...prev,
              [page.message_id]: [...current, page],
            };
          });
        }
      )
      .subscribe((status) => {
        setRealtimeConnected(status === "SUBSCRIBED");
      });

    return () => {
      supabase.removeChannel(channel);
      setRealtimeConnected(false);
    };
  }, [session, activeConversationId]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  async function handleNewConversation() {
    if (!session) return;
    setErrorBanner(null);
    try {
      const conv = await createConversation(session.access_token);
      setConversations((prev) => [conv, ...prev.filter((c) => c.id !== conv.id)]);
      setActiveConversationId(conv.id);
    } catch (err) {
      setErrorBanner(
        err instanceof Error ? err.message : "No se pudo crear la conversación"
      );
    }
  }

  async function handleDeleteConversation(convId: string) {
    if (!session) return;
    try {
      await deleteConversation(session.access_token, convId);
      setConversations((prev) => {
        const remaining = prev.filter((c) => c.id !== convId);
        if (activeConversationId === convId) {
          setActiveConversationId(remaining[0]?.id ?? null);
        }
        return remaining;
      });
    } catch (err) {
      setErrorBanner(
        err instanceof Error ? err.message : "No se pudo eliminar la conversación"
      );
    }
  }

  async function handleSendQuestion(e?: React.FormEvent, preset?: string) {
    if (e) e.preventDefault();
    if (!session || sending) return;
    const text = (preset ?? question).trim();
    if (!text) return;

    setSending(true);
    setErrorBanner(null);
    try {
      const res = await sendChatQuery(session.access_token, {
        conversation_id: activeConversationId,
        question: text,
        max_urls: maxPages,
      });
      setQuestion("");
      if (!activeConversationId || activeConversationId !== res.conversation_id) {
        setActiveConversationId(res.conversation_id);
        await loadConversations();
      }
    } catch (err) {
      setErrorBanner(
        err instanceof Error ? err.message : "Error enviando consulta al backend"
      );
    } finally {
      setSending(false);
    }
  }

  async function handleSignOut() {
    const supabase = getSupabaseBrowserClient();
    await supabase.auth.signOut();
    setShowChats(false);
    setSession(null);
    setConversations([]);
    setMessages([]);
    setActiveConversationId(null);
  }

  if (!configured) {
    return (
      <div className="flex min-h-screen items-center justify-center p-6">
        <div className="max-w-lg rounded-2xl border border-amber-500/30 bg-amber-500/10 p-6 text-sm text-amber-200">
          <h1 className="text-base font-semibold text-amber-300">
            Faltan variables de entorno en frontend/.env.local
          </h1>
          <p className="mt-2 leading-relaxed">
            Copia <code>frontend/.env.local.example</code> a{" "}
            <code>frontend/.env.local</code> y agrega{" "}
            <code>NEXT_PUBLIC_SUPABASE_URL</code> y{" "}
            <code>NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY</code>.
          </p>
        </div>
      </div>
    );
  }

  if (authLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Loader2 className="h-7 w-7 animate-spin text-emerald-400" />
      </div>
    );
  }

  if (!session) {
    return <MagicLinkLogin />;
  }

  return (
    <div
      className="flex h-dvh overflow-hidden bg-[#090d16]"
      onKeyDown={(event) => {
        if (event.key === "Escape" && showChats) closeChats();
      }}
    >
      {showChats && (
        <div
          aria-hidden="true"
          className="fixed inset-0 z-30 bg-black/60 md:hidden"
          onClick={closeChats}
        />
      )}
      <ConversationSidebar
        userEmail={session.user.email || "Usuario"}
        conversations={conversations}
        activeId={activeConversationId}
        mobileOpen={showChats}
        onClose={closeChats}
        onSelect={(id) => {
          setActiveConversationId(id);
          if (showChats) closeChats();
        }}
        onNew={() => {
          handleNewConversation();
          if (showChats) closeChats();
        }}
        onDelete={handleDeleteConversation}
        onSignOut={handleSignOut}
      />

      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* Header con estado de Supabase Realtime */}
        <header className="flex items-center gap-2 border-b border-slate-800/80 px-3 py-3.5 sm:px-6">
          <button
            ref={openChatsRef}
            type="button"
            aria-label="Abrir conversaciones"
            aria-expanded={showChats}
            aria-controls="conversation-sidebar"
            onClick={() => setShowChats(true)}
            className="flex min-h-11 shrink-0 items-center gap-2 rounded-lg px-2 text-sm font-medium text-slate-200 hover:bg-slate-800 md:hidden"
          >
            <Menu className="h-5 w-5" />
            Chats
          </button>
          <div className="min-w-0 flex-1">
            <h1 className="text-sm font-semibold text-white">
              Investigación y Comparación Bancaria
            </h1>
            <p className="hidden text-xs text-slate-400 lg:block">
              Gemini 3.1 Flash-Lite + Google Search Grounding + Crawl4AI + LangGraph
            </p>
          </div>

          <div
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border p-2 text-xs sm:px-3 sm:py-1 ${
              realtimeConnected
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-slate-700 bg-slate-900 text-slate-400"
            }`}
          >
            <Radio
              className={`h-3.5 w-3.5 ${realtimeConnected ? "animate-pulse" : ""}`}
            />
            <span className="sr-only lg:not-sr-only">
              {realtimeConnected ? "Supabase Realtime activo" : "Conectando Realtime..."}
            </span>
          </div>
        </header>

        {errorBanner && (
          <div className="mx-6 mt-3 flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{errorBanner}</span>
          </div>
        )}

        {/* Área de mensajes */}
        <div className="flex-1 overflow-y-auto px-3 py-4 sm:px-6 sm:py-6">
          {messages.length === 0 ? (
            <div className="mx-auto flex max-w-2xl flex-col items-center justify-center py-14 text-center">
              <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-500/30">
                <Sparkles className="h-6 w-6" />
              </div>
              <h2 className="text-xl font-semibold text-white">
                ¿Qué producto bancario quieres investigar hoy?
              </h2>
              <p className="mt-2 max-w-lg text-sm text-slate-400">
                Afinaré tu pregunta, buscaré páginas oficiales de bancos en
                Google, extraeré las tasas con Crawl4AI y recordaré tu contexto
                en Redis.
              </p>

              <div className="mt-8 grid w-full gap-2.5 sm:grid-cols-1">
                {SAMPLE_PROMPTS.map((sample) => (
                  <button
                    key={sample}
                    type="button"
                    onClick={() => handleSendQuestion(undefined, sample)}
                    className="rounded-xl border border-slate-800 bg-slate-900/60 px-4 py-3 text-left text-xs text-slate-300 transition hover:border-emerald-500/40 hover:bg-slate-900 hover:text-white"
                  >
                    {sample}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="mx-auto max-w-4xl space-y-5">
              {messages.map((msg) => {
                const isUser = msg.role === "user";
                const pages = scrapedByMessage[msg.id] || [];
                const fb = feedbackByMessage[msg.id];

                return (
                  <div
                    key={msg.id}
                    className={`flex ${isUser ? "justify-end" : "justify-start"}`}
                  >
                    <div
                      className={`min-w-0 max-w-full break-words rounded-2xl px-3 py-4 sm:max-w-[90%] sm:px-5 ${
                        isUser
                          ? "bg-emerald-500 text-slate-950"
                          : "w-full border border-slate-800/90 bg-slate-900/70 text-slate-100"
                      }`}
                    >
                      {isUser ? (
                        <p className="whitespace-pre-wrap text-sm font-medium">
                          {msg.content}
                        </p>
                      ) : msg.status !== "completed" ? (
                        <RealtimeProgress
                          status={msg.status}
                          detail={msg.error_message || msg.status_detail}
                          refinedQuery={msg.refined_query?.refined_query}
                          scrapedPages={pages}
                        />
                      ) : (
                        <>
                          <MarkdownText content={msg.content} />

                          <BankComparisonCard
                            data={msg.extracted_data}
                            evaluation={msg.evaluation_feedback}
                            scrapedPages={pages}
                          />

                          <FeedbackBar
                            messageId={msg.id}
                            accessToken={session.access_token}
                            langsmithRunId={msg.langsmith_run_id}
                            initialScore={fb?.score ?? null}
                            initialComment={fb?.comment ?? null}
                          />
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
              <div ref={messagesEndRef} />
            </div>
          )}
        </div>

        {/* Caja de envío de consulta */}
        <form
          onSubmit={handleSendQuestion}
          className="border-t border-slate-800/80 bg-[#0b101d] px-3 py-3 sm:px-6 sm:py-4"
        >
          <div className="mx-auto flex max-w-4xl flex-col gap-2.5 sm:flex-row sm:items-center sm:gap-3">
            <div
              className="inline-flex shrink-0 items-center gap-1.5 self-start rounded-xl border border-slate-700/80 bg-slate-950 px-2.5 py-2 text-xs text-slate-300 sm:self-auto"
              title="Cantidad de páginas bancarias a buscar y scrapear"
            >
              <Globe className="h-3.5 w-3.5 text-emerald-400" />
              <span className="text-slate-400">Páginas</span>
              <button
                type="button"
                aria-label="Disminuir páginas a buscar"
                disabled={sending || maxPages <= 1}
                onClick={() => setMaxPages((prev) => Math.max(1, prev - 1))}
                className="flex h-6 w-6 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-200 transition hover:border-emerald-500/50 hover:text-white disabled:cursor-not-allowed disabled:opacity-40"
              >
                <Minus className="h-3 w-3" />
              </button>
              <span className="w-6 text-center font-semibold tabular-nums text-white">
                {maxPages}
              </span>
              <button
                type="button"
                aria-label="Aumentar páginas a buscar"
                disabled={sending || maxPages >= 15}
                onClick={() => setMaxPages((prev) => Math.min(15, prev + 1))}
                className="flex h-6 w-6 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-200 transition hover:border-emerald-500/50 hover:text-white disabled:cursor-not-allowed disabled:opacity-40"
              >
                <Plus className="h-3 w-3" />
              </button>
            </div>

            <div className="flex min-w-0 flex-1 items-center gap-2 sm:gap-3">
              <input
                type="text"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Ej.: ¿Dónde saco el crédito más barato para un carro con 20% de inicial?"
                disabled={sending}
                className="min-w-0 flex-1 rounded-xl border border-slate-700/80 bg-slate-950 px-3 py-3 text-base text-white placeholder-slate-500 outline-none transition focus:border-emerald-500 focus:ring-2 focus:ring-emerald-500/20"
              />
              <button
                type="submit"
                disabled={sending || !question.trim()}
                className="inline-flex shrink-0 items-center gap-2 rounded-xl bg-emerald-500 px-3 sm:px-5 py-3 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {sending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Send className="h-4 w-4" />
                )}
                Consultar
              </button>
            </div>
          </div>
        </form>
      </main>
    </div>
  );
}
