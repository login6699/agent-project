import { useResearchStream } from "@/lib/useResearchStream";
import type { Message } from "@langchain/langgraph-sdk";
import { useState, useEffect, useRef, useCallback } from "react";
import { confirmResearchQueries, emptyResearchTrace, isFollowUpRequest, updateResearchTrace } from "@/lib/research-trace";
import type { ResearchTrace, ResearchUpdate } from "@/lib/research-trace";
import { WelcomeScreen } from "@/components/WelcomeScreen";
import { ChatMessagesView } from "@/components/ChatMessagesView";
import { apiUrl } from "@/lib/api";
import { clearDraft, emptySession, readDraft, saveDraft, sessionApi } from "@/lib/sessions";
import type { ResearchDraft, SessionSnapshot, SessionSummary, UploadedDocument, VisitorUsage } from "@/lib/sessions";

interface ResearchSessionProps {
  initialSession: SessionSnapshot;
  onSaved: (snapshot: SessionSnapshot) => void;
  onBusyChange: (busy: boolean) => void;
  recoveryDraft: ResearchDraft | null;
  onRecover: (snapshot: SessionSnapshot, draft: ResearchDraft) => void;
  onDraftConsumed: () => void;
  onUsageChanged: () => void;
}

function ResearchSession({ initialSession, onSaved, onBusyChange, recoveryDraft, onRecover, onDraftConsumed, onUsageChanged }: ResearchSessionProps) {
  const [researchTrace, setResearchTrace] = useState(initialSession.pending?.trace ?? emptyResearchTrace);
  const [threadId] = useState(initialSession.pending?.thread_id ?? initialSession.id);
  const savedPause = useRef<string | null>(null);
  const [historicalActivities, setHistoricalActivities] = useState<
    Record<string, ResearchTrace>
  >(initialSession.activities);
  const savedAnswerIds = useRef(new Set(Object.keys(initialSession.activities)));
  const scrollAreaRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastDraft, setLastDraft] = useState<ResearchDraft | null>(recoveryDraft);
  const [document, setDocument] = useState<UploadedDocument | null>(initialSession.document);
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [unsavedSnapshot, setUnsavedSnapshot] = useState<SessionSnapshot | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const thread = useResearchStream({
    threadId,
    sessionId: initialSession.id,
    document,
    onUpdateEvent: (event) => {
      setResearchTrace((trace) =>
        updateResearchTrace(trace, event as ResearchUpdate),
      );
    },
    onError: (error) => {
      setError(error instanceof Error ? error.message : "研究失败，请重试。");
    },
    onRunning: onDraftConsumed,
    onUsageChanged,
    onRestoreUpdates: (updates) => {
      if (updates.length) setResearchTrace(updates.reduce(updateResearchTrace, emptyResearchTrace));
    },
  });

  const messages = thread.messages.length > 0 ? thread.messages : initialSession.messages;

  const saveSnapshot = useCallback(async (snapshot: SessionSnapshot) => {
    setSaving(true);
    setSaveError(null);
    try {
      await sessionApi.save(snapshot);
      if (!snapshot.pending && snapshot.messages.at(-1)?.type === "ai") clearDraft(snapshot.id);
      setUnsavedSnapshot(null);
      onSaved(snapshot);
    } catch {
      setUnsavedSnapshot(snapshot);
      setSaveError("会话保存失败，请检查后端连接后重试。");
    } finally {
      setSaving(false);
    }
  }, [onSaved]);

  useEffect(() => {
    if (scrollAreaRef.current) {
      const scrollViewport = scrollAreaRef.current.querySelector(
        "[data-radix-scroll-area-viewport]"
      );
      if (scrollViewport) {
        scrollViewport.scrollTop = scrollViewport.scrollHeight;
      }
    }
  }, [thread.messages]);

  useEffect(() => {
    if (
      researchTrace.finalized &&
      !thread.isLoading &&
      thread.messages.length > 0
    ) {
      const lastMessage = thread.messages[thread.messages.length - 1];
      const messageId = lastMessage?.type === "ai" ? lastMessage.id : undefined;
      if (messageId && !savedAnswerIds.current.has(messageId)) {
        savedAnswerIds.current.add(messageId);
        const activities = { ...historicalActivities, [messageId]: researchTrace };
        const firstQuestion = thread.messages.find((message) => message.type === "human");
        const title = typeof firstQuestion?.content === "string"
          ? firstQuestion.content.trim().slice(0, 120) || "研究会话"
          : "研究会话";
        setHistoricalActivities((prev) =>
          prev[messageId] === researchTrace
            ? prev
            : { ...prev, [messageId]: researchTrace },
        );
        void saveSnapshot({
          id: initialSession.id,
          title,
          messages: thread.messages,
          activities,
          document,
          pending: null,
        });
      }
    }
  }, [thread.messages, thread.isLoading, researchTrace, historicalActivities, document, initialSession.id, saveSnapshot]);

  const handleSubmit = useCallback(
    (submittedInputValue: string, effort: string) => {
      if (!submittedInputValue.trim()) return;
      setError(null);
      setResearchTrace(emptyResearchTrace);
      const draft = { sessionId: initialSession.id, question: submittedInputValue, effort, document };
      setLastDraft(draft);
      saveDraft(draft);
      window.localStorage.setItem(ACTIVE_SESSION_KEY, initialSession.id);
      onDraftConsumed();

      // convert effort to, initial_search_query_count and max_research_loops
      // low means max 1 loop and 1 query
      // medium means max 3 loops and 3 queries
      // high means max 3 loops and 5 queries
      let initial_search_query_count = 0;
      let max_research_loops = 0;
      switch (effort) {
        case "low":
          initial_search_query_count = 1;
          max_research_loops = 1;
          break;
        case "medium":
          initial_search_query_count = 3;
          max_research_loops = 3;
          break;
        case "high":
          initial_search_query_count = 5;
          max_research_loops = 3;
          break;
      }

      const previousMessages = messages.at(-1)?.type === "human"
        && messages.at(-1)?.content === submittedInputValue
        ? messages.slice(0, -1)
        : messages;
      const newMessages: Message[] = [
        ...previousMessages,
        {
          type: "human",
          content: submittedInputValue,
          id: Date.now().toString(),
        },
      ];
      thread.submit({
        messages: newMessages,
        initial_search_query_count: initial_search_query_count,
        max_research_loops: max_research_loops,
        document_id: document?.document_id ?? null,
      });
    },
    [thread, document, messages, initialSession.id, onDraftConsumed]
  );

  const handleUpload = async (file: File) => {
    const isPdf = /\.pdf$/i.test(file.name);
    if (!/\.(md|txt|pdf)$/i.test(file.name)) {
      setUploadError("请选择 PDF、Markdown 或文本文件。");
      return;
    }
    if (file.size > (isPdf ? 5 * 1024 * 1024 : 400_000)) {
      setUploadError(isPdf ? "PDF 不能超过 5 MB。" : "文本文件不能超过 400 KB。");
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      let response: Response;
      if (isPdf) {
        const form = new FormData();
        form.append("file", file);
        response = await fetch(`${apiUrl}/api/documents/pdf`, { method: "POST", body: form });
      } else {
        const content = await file.text();
        response = await fetch(`${apiUrl}/api/documents`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: file.name, content }),
        });
      }
      const data = await response.json();
      if (!response.ok) {
        throw new Error(typeof data.detail === "string" ? data.detail : "文档上传失败，请检查文件内容。 ");
      }
      setDocument(data as UploadedDocument);
    } catch (uploadFailure) {
      setUploadError(uploadFailure instanceof Error ? uploadFailure.message : "文档上传失败，请重试。");
    } finally {
      setUploading(false);
    }
  };

  const handleCancel = useCallback(async () => {
    try {
      await thread.stop();
      window.location.reload();
    } catch {
      setError("无法停止研究，请检查后端连接后重试。");
    }
  }, [thread]);

  const interruptValue = thread.interrupt?.value;
  const pendingConfirmation = !thread.isLoading && isFollowUpRequest(interruptValue) ? interruptValue : null;
  const recovering = !!initialSession.pending && thread.history.length === 0;

  useEffect(() => {
    if (!pendingConfirmation || !threadId || thread.isLoading || thread.messages.length === 0) return;
    const signature = JSON.stringify([threadId, pendingConfirmation]);
    if (savedPause.current === signature) return;
    savedPause.current = signature;
    const question = thread.messages.find((message) => message.type === "human");
    const title = typeof question?.content === "string"
      ? question.content.trim().slice(0, 120) || "研究会话"
      : "研究会话";
    void saveSnapshot({
      id: initialSession.id,
      title,
      messages: thread.messages,
      activities: historicalActivities,
      document,
      pending: { thread_id: threadId, trace: researchTrace },
    });
  }, [pendingConfirmation, threadId, thread.isLoading, thread.messages, initialSession.id, historicalActivities, document, researchTrace, saveSnapshot]);

  useEffect(() => {
    onBusyChange(thread.isLoading || !!pendingConfirmation || recovering || uploading || saving || !!unsavedSnapshot);
  }, [thread.isLoading, pendingConfirmation, recovering, uploading, saving, unsavedSnapshot, onBusyChange]);

  const handleConfirmSearch = (queries: string[]) => {
    setResearchTrace((trace) => confirmResearchQueries(trace, queries));
    thread.submit(null, { command: { resume: { follow_up_queries: queries } } });
  };

  const handleRecover = () => {
    const recent = [...messages].reverse().find((message) => message.type === "human");
    const draft = lastDraft ?? (typeof recent?.content === "string"
      ? { sessionId: initialSession.id, question: recent.content, effort: "medium", document }
      : null);
    if (!draft) return;
    const previousMessages = initialSession.pending && initialSession.messages.at(-1)?.type === "human"
      ? initialSession.messages.slice(0, -1)
      : initialSession.messages;
    onRecover({ ...initialSession, document, pending: null, messages: previousMessages }, draft);
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-neutral-800 text-neutral-100 font-sans antialiased">
      {saveError && (
        <div role="alert" className="bg-amber-900 px-4 py-2 text-sm text-amber-100">
          {saveError}{" "}
          <button type="button" className="underline" onClick={() => unsavedSnapshot && void saveSnapshot(unsavedSnapshot)}>重试保存</button>
        </div>
      )}
      {error && (
        <div role="alert" className="bg-amber-900 px-4 py-2 text-sm text-amber-100">
          <span>{error.includes("404") && error.includes("Thread")
            ? "后端找不到这次研究的运行状态，可能在研究过程中重启了。"
            : error}</span>
          {" "}
          {(lastDraft || messages.some((message) => message.type === "human")) && (
            <button type="button" className="ml-2 underline" onClick={handleRecover}>返回并重新填写问题</button>
          )}
          <button type="button" className="ml-3 underline" onClick={() => setError(null)}>关闭提示</button>
        </div>
      )}
      <main className="h-full w-full max-w-4xl mx-auto">
          {recovering ? (
            <p className="p-4 text-sm text-neutral-300">正在恢复暂停的研究…</p>
          ) : messages.length === 0 ? (
            <WelcomeScreen
              handleSubmit={handleSubmit}
              isLoading={thread.isLoading}
              onCancel={handleCancel}
              document={document}
              uploading={uploading}
              uploadError={uploadError}
              onUpload={handleUpload}
              onRemoveDocument={() => { setDocument(null); setUploadError(null); }}
              initialQuestion={recoveryDraft?.question}
              initialEffort={recoveryDraft?.effort}
            />
          ) : (
            <ChatMessagesView
              messages={messages}
              isLoading={thread.isLoading}
              scrollAreaRef={scrollAreaRef}
              onSubmit={handleSubmit}
              onCancel={handleCancel}
              liveActivity={researchTrace}
              historicalActivities={historicalActivities}
              pendingConfirmation={pendingConfirmation}
              onConfirmSearch={handleConfirmSearch}
              confirmationDisabled={saving || !!unsavedSnapshot}
              document={document}
              uploading={uploading}
              uploadError={uploadError}
              onUpload={handleUpload}
              onRemoveDocument={() => { setDocument(null); setUploadError(null); }}
              initialQuestion={recoveryDraft?.question}
              initialEffort={recoveryDraft?.effort}
            />
          )}
      </main>
    </div>
  );
}

const ACTIVE_SESSION_KEY = "research-workbench-active-session";

async function validatePending(snapshot: SessionSnapshot): Promise<{ snapshot: SessionSnapshot; warning: string | null }> {
  if (!snapshot.pending) return { snapshot, warning: null };
  try {
    const response = await fetch(`${apiUrl}/api/research/${snapshot.pending.thread_id}`);
    if (!response.ok) throw new Error("thread unavailable");
    const state = await response.json() as { interrupt?: unknown; status?: string };
    if (!isFollowUpRequest(state.interrupt) && state.status !== "running" && state.status !== "completed") {
      throw new Error("thread no longer available");
    }
    return { snapshot, warning: null };
  } catch {
    return {
      snapshot: { ...snapshot, pending: null },
      warning: "暂停的研究状态无法恢复，你可以根据已保存的问题重新发起研究。",
    };
  }
}

export default function App() {
  const [session, setSession] = useState<SessionSnapshot>(emptySession);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [recoveryDraft, setRecoveryDraft] = useState<ResearchDraft | null>(null);
  const [sessionVersion, setSessionVersion] = useState(0);
  const [visitorUsage, setVisitorUsage] = useState<(VisitorUsage & { receivedAt: number }) | null>(null);
  const [clock, setClock] = useState(() => Date.now());
  const refreshUsage = useCallback(() => {
    void sessionApi.usage()
      .then((result) => { const now = Date.now(); setClock(now); setVisitorUsage({ ...result, receivedAt: now }); })
      .catch(() => setVisitorUsage(null));
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 10000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    let active = true;
    async function restore() {
      try {
        const items = await sessionApi.list();
        refreshUsage();
        const lastId = window.localStorage.getItem(ACTIVE_SESSION_KEY);
        const saved = lastId && items.some((item) => item.id === lastId)
          ? await sessionApi.get(lastId)
          : null;
        const restored = saved ? await validatePending(saved) : null;
        const draft = readDraft();
        if (!active) return;
        setSessions(items);
        if (restored) {
          setSession(restored.snapshot);
          if (restored.warning) setLoadError(restored.warning);
          if (!restored.snapshot.pending && draft?.sessionId === restored.snapshot.id) setRecoveryDraft(draft);
        } else if (draft && !items.some((item) => item.id === draft.sessionId)) {
          setSession({ ...emptySession(), id: draft.sessionId, document: draft.document ?? null });
          setRecoveryDraft(draft);
          setLoadError("上次研究尚未完成，已将问题放回输入框，你可以重新发起。");
        }
      } catch {
        if (active) setLoadError("无法读取历史会话，请检查后端服务并刷新页面。");
      } finally {
        if (active) setLoading(false);
      }
    }
    void restore();
    return () => { active = false; };
  }, [refreshUsage]);

  const handleSaved = useCallback((snapshot: SessionSnapshot) => {
    setSession(snapshot);
    window.localStorage.setItem(ACTIVE_SESSION_KEY, snapshot.id);
    setSessions((items) => [
      { id: snapshot.id, title: snapshot.title, updated_at: Date.now() / 1000 },
      ...items.filter((item) => item.id !== snapshot.id),
    ]);
  }, []);

  const handleSelect = async (id: string) => {
    if (id === session.id) return;
    setLoading(true);
    setLoadError(null);
    try {
      const selected = await validatePending(await sessionApi.get(id));
      setSession(selected.snapshot);
      const draft = readDraft();
      setRecoveryDraft(!selected.snapshot.pending && draft?.sessionId === id ? draft : null);
      if (selected.warning) setLoadError(selected.warning);
      window.localStorage.setItem(ACTIVE_SESSION_KEY, id);
    } catch {
      setLoadError("无法读取所选会话，请检查后端连接。");
    } finally {
      setLoading(false);
    }
  };

  const handleNew = () => {
    setSession(emptySession());
    setRecoveryDraft(null);
    window.localStorage.removeItem(ACTIVE_SESSION_KEY);
    setLoadError(null);
  };

  const handleRecover = (snapshot: SessionSnapshot, draft: ResearchDraft) => {
    saveDraft(draft);
    setSession(snapshot);
    setRecoveryDraft(draft);
    setSessionVersion((version) => version + 1);
    setBusy(false);
  };

  const handleDelete = async () => {
    if (!window.confirm("确定删除这条研究记录吗？此操作无法撤销，上传的文档不会被删除。")) return;
    setLoading(true);
    setLoadError(null);
    try {
      await sessionApi.remove(session.id);
      setSessions((items) => items.filter((item) => item.id !== session.id));
      handleNew();
    } catch {
      setLoadError("删除失败，请检查后端连接后重试。");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex h-screen min-h-0 flex-col bg-neutral-800 text-neutral-100">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b border-neutral-700 px-4 py-2">
        <span className="text-sm font-semibold">研究工作台</span>
        <label className="sr-only" htmlFor="research-session">历史会话</label>
        <select
          id="research-session"
          value={session.id}
          disabled={loading || busy}
          onChange={(event) => void handleSelect(event.target.value)}
          className="min-w-0 flex-1 rounded-md border border-neutral-600 bg-neutral-900 px-3 py-2 text-sm text-neutral-100 disabled:opacity-50"
        >
          {!sessions.some((item) => item.id === session.id) && <option value={session.id}>新研究</option>}
          {sessions.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select>
        <button type="button" onClick={handleNew} disabled={loading || busy} className="rounded-md border border-neutral-600 px-3 py-2 text-sm hover:bg-neutral-700 disabled:opacity-50">新建研究</button>
        <button type="button" onClick={() => void handleDelete()} disabled={loading || busy || !sessions.some((item) => item.id === session.id)} className="rounded-md border border-neutral-600 px-3 py-2 text-sm text-red-300 hover:bg-neutral-700 disabled:opacity-50">删除记录</button>
      </header>
      {visitorUsage && (
        <p className="px-4 py-1 text-xs text-neutral-400">
          {visitorUsage.expires_at
            ? `体验剩余约 ${Math.max(0, Math.ceil((visitorUsage.expires_at * 1000 - visitorUsage.server_time * 1000 - (clock - visitorUsage.receivedAt)) / 60000))} 分钟`
            : `首次研究后可体验 ${visitorUsage.minutes} 分钟`}
          {" · "}剩余 {Math.max(0, visitorUsage.research_limit - visitorUsage.researches_used)} 次研究
        </p>
      )}
      {loadError && <p role="alert" className="bg-amber-900 px-4 py-2 text-sm text-amber-100">{loadError}</p>}
      <div className="min-h-0 flex-1">
        {loading ? <p className="p-4 text-sm text-neutral-400">正在读取会话…</p> : (
          <ResearchSession key={`${session.id}-${sessionVersion}`} initialSession={session} onSaved={handleSaved} onBusyChange={setBusy} recoveryDraft={recoveryDraft} onRecover={handleRecover} onDraftConsumed={() => { setRecoveryDraft(null); setLoadError(null); }} onUsageChanged={refreshUsage} />
        )}
      </div>
    </div>
  );
}
