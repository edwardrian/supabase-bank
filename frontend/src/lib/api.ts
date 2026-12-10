import type { Conversation } from "@/types/bank";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export async function requestInstantLogin(email: string): Promise<{
  email: string;
  token_hash: string;
  verification_type: string;
}> {
  const res = await fetch(`${API_URL}/api/auth/instant`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ email }),
  });

  if (!res.ok) {
    let detail = `Error HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      detail = errBody.detail || detail;
    } catch {
      // ignore json parse error
    }
    throw new Error(detail);
  }

  return (await res.json()) as {
    email: string;
    token_hash: string;
    verification_type: string;
  };
}

async function authedFetch<T>(
  path: string,
  accessToken: string,
  init?: RequestInit
): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${accessToken}`,
      ...(init?.headers || {}),
    },
  });

  if (!res.ok) {
    let detail = `Error HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      detail = errBody.detail || detail;
    } catch {
      // ignore json parse error
    }
    throw new Error(detail);
  }

  return (await res.json()) as T;
}

export async function createConversation(
  accessToken: string,
  title?: string
): Promise<Conversation> {
  const data = await authedFetch<{ conversation: Conversation }>(
    "/api/conversations",
    accessToken,
    {
      method: "POST",
      body: JSON.stringify({ title }),
    }
  );
  return data.conversation;
}

export async function deleteConversation(
  accessToken: string,
  conversationId: string
): Promise<void> {
  await authedFetch(`/api/conversations/${conversationId}`, accessToken, {
    method: "DELETE",
  });
}

export async function sendChatQuery(
  accessToken: string,
  payload: { conversation_id?: string | null; question: string; max_urls?: number }
): Promise<{
  conversation_id: string;
  user_message_id: string;
  assistant_message_id: string;
  langsmith_run_id: string;
}> {
  return authedFetch("/api/chat", accessToken, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function submitMessageFeedback(
  accessToken: string,
  payload: { message_id: string; score: -1 | 1; comment?: string }
): Promise<{ ok: boolean; langsmith_synced: boolean }> {
  return authedFetch("/api/feedback", accessToken, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
