import { useEffect, useRef, useState } from "react";
import type { Message } from "@langchain/langgraph-sdk";
import { apiUrl } from "@/lib/api";
import type { ResearchUpdate } from "@/lib/research-trace";

type Input = {
  messages: Message[];
  initial_search_query_count: number;
  max_research_loops: number;
  document_id: string | null;
};

type Options = {
  threadId: string;
  sessionId: string;
  document: { document_id: string; name: string; chunk_count: number } | null;
  onUpdateEvent: (event: ResearchUpdate) => void;
  onError: (error: unknown) => void;
  onRunning?: () => void;
  onUsageChanged?: () => void;
  onRestoreUpdates: (updates: ResearchUpdate[]) => void;
};

type ServerState = {
  messages: Message[];
  interrupt: unknown;
  run_id: string | null;
  status: string;
  updates: { node: string; data: unknown }[];
  draft: string;
  last_event_id: number;
};

type StreamEvent = {
  type: string;
  node?: string;
  data?: unknown;
  text?: string;
  value?: unknown;
  message?: string;
  status?: string;
  messages?: Message[];
};

class ResearchError extends Error {}

async function responseJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string };
    throw new Error(body.detail || `请求失败（${response.status}）`);
  }
  return response.json() as Promise<T>;
}

export function useResearchStream(options: Options) {
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const [messages, setMessages] = useState<Message[]>([]);
  const [isLoading, setLoading] = useState(true);
  const [interrupt, setInterrupt] = useState<{ value: unknown }>();
  const [history, setHistory] = useState<object[]>([]);
  const controller = useRef<AbortController | null>(null);
  const activeRun = useRef<string | null>(null);

  async function stream(runId: string, signal: AbortSignal, cursor: { value: number; text: string }) {
    const response = await fetch(`${apiUrl}/api/research/runs/${runId}/events?after=${cursor.value}`, { signal });
    if (!response.ok || !response.body) throw new Error("无法连接研究事件流。");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, "\n");
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        const id = frame.split("\n").find((line) => line.startsWith("id: "));
        if (id) cursor.value = Number(id.slice(4));
        const data = frame.split("\n").find((line) => line.startsWith("data: "));
        if (!data) continue;
        const event = JSON.parse(data.slice(6)) as StreamEvent;
        if (event.type === "status" && event.status === "running") {
          cursor.text = "";
          setMessages((previous) => previous.filter((item) => item.id !== `stream-${runId}`));
        } else if (event.type === "node-update" && event.node) {
          optionsRef.current.onUpdateEvent({ [event.node]: event.data } as ResearchUpdate);
        } else if (event.type === "text-delta" && event.text) {
          cursor.text += event.text;
          const draft: Message = { type: "ai", id: `stream-${runId}`, content: cursor.text };
          setMessages((previous) => {
            const base = previous.filter((item) => item.id !== draft.id);
            return [...base, draft];
          });
        } else if (event.type === "interrupt") {
          setInterrupt({ value: event.value });
        } else if (event.type === "done" && event.messages) {
          setMessages(event.messages);
          setInterrupt(undefined);
        } else if (event.type === "error") {
          throw new ResearchError(event.message || "研究运行失败。");
        }
      }
      if (done) break;
    }
  }

  async function follow(runId: string, signal: AbortSignal, after = 0, text = "") {
    if (activeRun.current === runId) return;
    activeRun.current = runId;
    setLoading(true);
    try {
      const cursor = { value: after, text };
      let attempts = 0;
      while (!signal.aborted) {
        try {
          await stream(runId, signal, cursor);
          const current = await responseJson<ServerState>(`${apiUrl}/api/research/${optionsRef.current.threadId}`);
          if (current.status !== "running") break;
          if (++attempts >= 3) throw new ResearchError("研究连接已断开，请刷新页面恢复。");
          await new Promise((resolve) => setTimeout(resolve, 500 * attempts));
        } catch (error) {
          if (error instanceof ResearchError || signal.aborted || ++attempts >= 3) throw error;
          await new Promise((resolve) => setTimeout(resolve, 500 * attempts));
        }
      }
      if (!signal.aborted) {
        const state = await responseJson<ServerState>(`${apiUrl}/api/research/${optionsRef.current.threadId}`);
        setMessages(state.messages);
        setInterrupt(state.interrupt ? { value: state.interrupt } : undefined);
        setHistory([{}]);
      }
    } catch (error) {
      if (!signal.aborted) optionsRef.current.onError(error);
    } finally {
      if (activeRun.current === runId) {
        activeRun.current = null;
        if (!signal.aborted) setLoading(false);
      }
    }
  }

  useEffect(() => {
    const abort = new AbortController();
    controller.current = abort;
    setHistory([]);
    setLoading(true);
    async function load() {
      try {
        const state = await responseJson<ServerState>(`${apiUrl}/api/research/${options.threadId}`, { signal: abort.signal });
        if (abort.signal.aborted) return;
        setMessages(state.messages);
        setInterrupt(state.interrupt ? { value: state.interrupt } : undefined);
        optionsRef.current.onRestoreUpdates(
          state.updates.map(({ node, data }) => ({ [node]: data }) as ResearchUpdate),
        );
        if (state.draft && state.run_id) {
          setMessages([...state.messages, { type: "ai", id: `stream-${state.run_id}`, content: state.draft }]);
        }
        setHistory([{}]);
        if (state.status === "running" && state.run_id) {
          optionsRef.current.onRunning?.();
          await follow(state.run_id, abort.signal, state.last_event_id, state.draft);
        } else {
          if (state.interrupt) optionsRef.current.onRunning?.();
          setLoading(false);
        }
      } catch (error) {
        if (!abort.signal.aborted) {
          setLoading(false);
          optionsRef.current.onError(error);
        }
      }
    }
    void load();
    return () => { abort.abort(); activeRun.current = null; };
    // 只在线程切换时重新读取；回调通过 ref 读取最新值。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [options.threadId]);

  function submit(input: Input | null, settings?: { command?: { resume: unknown } }) {
    if (input) setMessages(input.messages);
    setInterrupt(undefined);
    setLoading(true);
    const signal = controller.current?.signal;
    if (!signal) return;
    void (async () => {
      try {
        const body = input
          ? { input, session_id: optionsRef.current.sessionId, document: optionsRef.current.document }
          : { resume: settings?.command?.resume };
        const result = await responseJson<{ run_id: string }>(
          `${apiUrl}/api/research/${optionsRef.current.threadId}/runs`,
          { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal },
        );
        if (input) optionsRef.current.onUsageChanged?.();
        await follow(result.run_id, signal);
      } catch (error) {
        if (!signal.aborted) {
          optionsRef.current.onUsageChanged?.();
          setLoading(false);
          optionsRef.current.onError(error);
        }
      }
    })();
  }

  async function stop() {
    await fetch(`${apiUrl}/api/research/${optionsRef.current.threadId}/stop`, { method: "POST" });
    controller.current?.abort();
  }

  return { messages, isLoading, interrupt, history, submit, stop };
}
