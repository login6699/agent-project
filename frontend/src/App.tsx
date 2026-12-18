import { useStream } from "@langchain/langgraph-sdk/react";
import type { Message } from "@langchain/langgraph-sdk";
import { useState, useEffect, useRef, useCallback } from "react";
import { confirmResearchQueries, emptyResearchTrace, isFollowUpRequest, updateResearchTrace } from "@/lib/research-trace";
import type { ResearchTrace, ResearchUpdate } from "@/lib/research-trace";
import { WelcomeScreen } from "@/components/WelcomeScreen";
import { ChatMessagesView } from "@/components/ChatMessagesView";
import { Button } from "@/components/ui/button";
import { apiUrl } from "@/lib/api";

export interface UploadedDocument {
  document_id: string;
  name: string;
  chunk_count: number;
}

export default function App() {
  const [researchTrace, setResearchTrace] = useState(emptyResearchTrace);
  const [historicalActivities, setHistoricalActivities] = useState<
    Record<string, ResearchTrace>
  >({});
  const scrollAreaRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [document, setDocument] = useState<UploadedDocument | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const thread = useStream<{
    messages: Message[];
    initial_search_query_count: number;
    max_research_loops: number;
    document_id: string | null;
  }>({
    apiUrl,
    assistantId: "agent",
    messagesKey: "messages",
    onUpdateEvent: (event) => {
      setResearchTrace((trace) =>
        updateResearchTrace(trace, event as ResearchUpdate),
      );
    },
    onError: (error) => {
      setError(error instanceof Error ? error.message : "研究失败，请重试。");
    },
  });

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
      if (messageId) {
        setHistoricalActivities((prev) =>
          prev[messageId] === researchTrace
            ? prev
            : { ...prev, [messageId]: researchTrace },
        );
      }
    }
  }, [thread.messages, thread.isLoading, researchTrace]);

  const handleSubmit = useCallback(
    (submittedInputValue: string, effort: string) => {
      if (!submittedInputValue.trim()) return;
      setError(null);
      setResearchTrace(emptyResearchTrace);

      // convert effort to, initial_search_query_count and max_research_loops
      // low means max 1 loop and 1 query
      // medium means max 3 loops and 3 queries
      // high means max 10 loops and 5 queries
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
          max_research_loops = 10;
          break;
      }

      const newMessages: Message[] = [
        ...(thread.messages || []),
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
    [thread, document]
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

  const handleCancel = useCallback(() => {
    thread.stop();
    window.location.reload();
  }, [thread]);

  const interruptValue = thread.interrupt?.value;
  const pendingConfirmation = isFollowUpRequest(interruptValue) ? interruptValue : null;

  const handleConfirmSearch = (queries: string[]) => {
    setResearchTrace((trace) => confirmResearchQueries(trace, queries));
    thread.submit(null, { command: { resume: { follow_up_queries: queries } } });
  };

  return (
    <div className="flex h-screen bg-neutral-800 text-neutral-100 font-sans antialiased">
      <main className="h-full w-full max-w-4xl mx-auto">
          {error ? (
            <div className="flex flex-col items-center justify-center h-full">
              <div className="flex flex-col items-center justify-center gap-4">
                <h1 className="text-2xl text-red-400 font-bold">Error</h1>
                <p className="text-red-400">{error}</p>

                <Button
                  variant="destructive"
                  onClick={() => window.location.reload()}
                >
                  Retry
                </Button>
              </div>
            </div>
          ) : thread.messages.length === 0 ? (
            <WelcomeScreen
              handleSubmit={handleSubmit}
              isLoading={thread.isLoading}
              onCancel={handleCancel}
              document={document}
              uploading={uploading}
              uploadError={uploadError}
              onUpload={handleUpload}
              onRemoveDocument={() => { setDocument(null); setUploadError(null); }}
            />
          ) : (
            <ChatMessagesView
              messages={thread.messages}
              isLoading={thread.isLoading}
              scrollAreaRef={scrollAreaRef}
              onSubmit={handleSubmit}
              onCancel={handleCancel}
              liveActivity={researchTrace}
              historicalActivities={historicalActivities}
              pendingConfirmation={pendingConfirmation}
              onConfirmSearch={handleConfirmSearch}
              document={document}
              uploading={uploading}
              uploadError={uploadError}
              onUpload={handleUpload}
              onRemoveDocument={() => { setDocument(null); setUploadError(null); }}
            />
          )}
      </main>
    </div>
  );
}
