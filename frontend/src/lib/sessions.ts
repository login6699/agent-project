import type { Message } from "@langchain/langgraph-sdk";
import type { ResearchTrace } from "@/lib/research-trace";
import { apiUrl } from "@/lib/api";

export interface UploadedDocument {
  document_id: string;
  name: string;
  chunk_count: number;
}

export interface SessionSnapshot {
  id: string;
  title: string;
  messages: Message[];
  activities: Record<string, ResearchTrace>;
  document: UploadedDocument | null;
  pending?: { thread_id: string; trace: ResearchTrace } | null;
}

export interface SessionSummary {
  id: string;
  title: string;
  updated_at: number;
}

export interface VisitorUsage {
  research_limit: number;
  researches_used: number;
  minutes: number;
  expires_at: number | null;
  server_time: number;
}

export interface ResearchDraft {
  sessionId: string;
  question: string;
  effort: string;
  document: UploadedDocument | null;
}

const DRAFT_KEY = "research-workbench-draft";

export function saveDraft(draft: ResearchDraft) {
  try { window.sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch { /* 存储不可用时仍允许研究 */ }
}

export function readDraft(): ResearchDraft | null {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(DRAFT_KEY) ?? "null") as ResearchDraft | null;
    return value && typeof value.sessionId === "string" && typeof value.question === "string"
      && ["low", "medium", "high"].includes(value.effort) ? value : null;
  } catch {
    return null;
  }
}

export function clearDraft(sessionId: string) {
  try {
    if (readDraft()?.sessionId === sessionId) window.sessionStorage.removeItem(DRAFT_KEY);
  } catch { /* 存储不可用时无需清理 */ }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${apiUrl}${path}`, options);
  if (!response.ok) throw new Error(`会话服务请求失败（${response.status}）`);
  return response.json() as Promise<T>;
}

export const sessionApi = {
  list: () => request<SessionSummary[]>("/api/sessions"),
  usage: () => request<VisitorUsage>("/api/usage"),
  get: (id: string) => request<SessionSnapshot>(`/api/sessions/${id}`),
  remove: async (id: string) => {
    const response = await fetch(`${apiUrl}/api/sessions/${id}`, { method: "DELETE" });
    if (!response.ok) throw new Error(`删除失败（${response.status}）`);
  },
  save: (snapshot: SessionSnapshot) => request<{ id: string }>(
    `/api/sessions/${snapshot.id}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: snapshot.title,
        messages: snapshot.messages,
        activities: snapshot.activities,
        document: snapshot.document,
        pending: snapshot.pending ?? null,
      }),
    },
  ),
};

export function emptySession(): SessionSnapshot {
  return { id: crypto.randomUUID(), title: "新研究", messages: [], activities: {}, document: null };
}
