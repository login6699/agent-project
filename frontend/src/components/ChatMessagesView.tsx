import type React from "react";
import type { Message } from "@langchain/langgraph-sdk";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Copy, CopyCheck } from "lucide-react";
import { InputForm } from "@/components/InputForm";
import { Button } from "@/components/ui/button";
import { useState } from "react";
import ReactMarkdown from "react-markdown";
import type { Components } from "react-markdown";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { apiUrl } from "@/lib/api";
import type { UploadedDocument } from "@/lib/sessions";
import { ActivityTimeline } from "@/components/ActivityTimeline";
import { ConfirmSearch } from "@/components/ConfirmSearch";
import type { FollowUpRequest, ResearchTrace } from "@/lib/research-trace";

const mdComponents: Components = {
  h1: ({ className, children }) => (
    <h1 className={cn("text-2xl font-bold mt-4 mb-2", className)}>
      {children}
    </h1>
  ),
  h2: ({ className, children }) => (
    <h2 className={cn("text-xl font-bold mt-3 mb-2", className)}>
      {children}
    </h2>
  ),
  h3: ({ className, children }) => (
    <h3 className={cn("text-lg font-bold mt-3 mb-1", className)}>
      {children}
    </h3>
  ),
  p: ({ className, children }) => (
    <p className={cn("mb-3 leading-7", className)}>
      {children}
    </p>
  ),
  a: ({ className, children, href, title }) => {
    // 模型输出时先出现占位引用；完成后后端将其替换成真实来源。
    if (href?.startsWith("https://vertexaisearch.cloud.google.com/id/")) {
      return <span className="text-xs text-neutral-400" title="来源链接尚未解析">{children}</span>;
    }
    return (
      <Badge className="text-xs mx-0.5">
        <a
          className={cn("text-blue-400 hover:text-blue-300 text-xs", className)}
          href={href?.startsWith("/api/documents/") ? `${apiUrl}${href}` : href}
          target="_blank"
          rel="noopener noreferrer"
          title={title}
        >
          {children}
        </a>
      </Badge>
    );
  },
  ul: ({ className, children }) => (
    <ul className={cn("list-disc pl-6 mb-3", className)}>
      {children}
    </ul>
  ),
  ol: ({ className, children, start }) => (
    <ol className={cn("list-decimal pl-6 mb-3", className)} start={start}>
      {children}
    </ol>
  ),
  li: ({ className, children }) => (
    <li className={cn("mb-1", className)}>
      {children}
    </li>
  ),
  blockquote: ({ className, children }) => (
    <blockquote
      className={cn(
        "border-l-4 border-neutral-600 pl-4 italic my-3 text-sm",
        className
      )}
    >
      {children}
    </blockquote>
  ),
  code: ({ className, children }) => (
    <code
      className={cn(
        "bg-neutral-900 rounded px-1 py-0.5 font-mono text-xs",
        className
      )}
    >
      {children}
    </code>
  ),
  pre: ({ className, children }) => (
    <pre
      className={cn(
        "bg-neutral-900 p-3 rounded-lg overflow-x-auto font-mono text-xs my-3",
        className
      )}
    >
      {children}
    </pre>
  ),
  hr: ({ className }) => (
    <hr className={cn("border-neutral-600 my-4", className)} />
  ),
  table: ({ className, children }) => (
    <div className="my-3 overflow-x-auto">
      <table className={cn("border-collapse w-full", className)}>
        {children}
      </table>
    </div>
  ),
  th: ({ className, children, align }) => (
    <th
      className={cn(
        "border border-neutral-600 px-3 py-2 text-left font-bold",
        className
      )}
      align={align}
    >
      {children}
    </th>
  ),
  td: ({ className, children, align }) => (
    <td
      className={cn("border border-neutral-600 px-3 py-2", className)}
      align={align}
    >
      {children}
    </td>
  ),
};

// Props for HumanMessageBubble
interface HumanMessageBubbleProps {
  message: Message;
  mdComponents: typeof mdComponents;
}

// HumanMessageBubble Component
const HumanMessageBubble: React.FC<HumanMessageBubbleProps> = ({
  message,
  mdComponents,
}) => {
  return (
    <div
      className={`text-white rounded-3xl break-words min-h-7 bg-neutral-700 max-w-[100%] sm:max-w-[90%] px-4 pt-3 rounded-br-lg`}
    >
      <ReactMarkdown components={mdComponents}>
        {typeof message.content === "string"
          ? message.content
          : JSON.stringify(message.content)}
      </ReactMarkdown>
    </div>
  );
};

// Props for AiMessageBubble
interface AiMessageBubbleProps {
  message: Message;
  historicalActivity: ResearchTrace | undefined;
  liveActivity: ResearchTrace;
  isLastMessage: boolean;
  isOverallLoading: boolean;
  mdComponents: typeof mdComponents;
  handleCopy: (text: string, messageId: string) => void;
  copiedMessageId: string | null;
}

// AiMessageBubble Component
const AiMessageBubble: React.FC<AiMessageBubbleProps> = ({
  message,
  historicalActivity,
  liveActivity,
  isLastMessage,
  isOverallLoading,
  mdComponents,
  handleCopy,
  copiedMessageId,
}) => {
  // Determine which activity events to show and if it's for a live loading message
  const activityForThisBubble =
    isLastMessage && isOverallLoading ? liveActivity : historicalActivity;
  const isLiveActivityForThisBubble = isLastMessage && isOverallLoading;

  return (
    <div className={`relative break-words flex flex-col`}>
      {activityForThisBubble && (
        <div className="mb-3 border-b border-neutral-700 pb-3 text-xs">
          <ActivityTimeline
            trace={activityForThisBubble}
            isLoading={isLiveActivityForThisBubble}
          />
        </div>
      )}
      <ReactMarkdown components={mdComponents}>
        {typeof message.content === "string"
          ? message.content
          : JSON.stringify(message.content)}
      </ReactMarkdown>
      <Button
        variant="default"
        className={`cursor-pointer bg-neutral-700 border-neutral-600 text-neutral-300 self-end ${
          message.content.length > 0 ? "visible" : "hidden"
        }`}
        onClick={() =>
          handleCopy(
            typeof message.content === "string"
              ? message.content
              : JSON.stringify(message.content),
            message.id!
          )
        }
      >
        {copiedMessageId === message.id ? "已复制" : "复制"}
        {copiedMessageId === message.id ? <CopyCheck /> : <Copy />}
      </Button>
    </div>
  );
};

interface ChatMessagesViewProps {
  messages: Message[];
  isLoading: boolean;
  scrollAreaRef: React.RefObject<HTMLDivElement | null>;
  onSubmit: (inputValue: string, effort: string) => void;
  onCancel: () => void;
  liveActivity: ResearchTrace;
  historicalActivities: Record<string, ResearchTrace>;
  pendingConfirmation: FollowUpRequest | null;
  onConfirmSearch: (queries: string[]) => void;
  confirmationDisabled: boolean;
  document: UploadedDocument | null;
  uploading: boolean;
  uploadError: string | null;
  onUpload: (file: File) => void;
  onRemoveDocument: () => void;
  initialQuestion?: string;
  initialEffort?: string;
}

export function ChatMessagesView({
  messages,
  isLoading,
  scrollAreaRef,
  onSubmit,
  onCancel,
  liveActivity,
  historicalActivities,
  pendingConfirmation,
  onConfirmSearch,
  confirmationDisabled,
  document,
  uploading,
  uploadError,
  onUpload,
  onRemoveDocument,
  initialQuestion,
  initialEffort,
}: ChatMessagesViewProps) {
  const [copiedMessageId, setCopiedMessageId] = useState<string | null>(null);

  const handleCopy = async (text: string, messageId: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedMessageId(messageId);
      setTimeout(() => setCopiedMessageId(null), 2000); // Reset after 2 seconds
    } catch (err) {
      console.error("Failed to copy text: ", err);
    }
  };
  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="min-h-0 flex-1 overflow-y-auto" ref={scrollAreaRef}>
        <div className="p-4 md:p-6 space-y-2 max-w-4xl mx-auto pt-16">
          {messages.map((message, index) => {
            const isLast = index === messages.length - 1;
            return (
              <div key={message.id || `msg-${index}`} className="space-y-3">
                <div
                  className={`flex items-start gap-3 ${
                    message.type === "human" ? "justify-end" : ""
                  }`}
                >
                  {message.type === "human" ? (
                    <HumanMessageBubble
                      message={message}
                      mdComponents={mdComponents}
                    />
                  ) : (
                    <AiMessageBubble
                      message={message}
                      historicalActivity={historicalActivities[message.id!]}
                      liveActivity={liveActivity}
                      isLastMessage={isLast}
                      isOverallLoading={isLoading} // Pass global loading state
                      mdComponents={mdComponents}
                      handleCopy={handleCopy}
                      copiedMessageId={copiedMessageId}
                    />
                  )}
                </div>
              </div>
            );
          })}
          {(isLoading || pendingConfirmation) &&
            (messages.length === 0 ||
              messages[messages.length - 1].type === "human") && (
              <div className="flex items-start gap-3 mt-3">
                <ActivityTimeline trace={liveActivity} isLoading={isLoading} isPaused={!!pendingConfirmation} />
              </div>
            )}
          {pendingConfirmation && (
            <div className="mt-4">
              <ConfirmSearch
                key={JSON.stringify(pendingConfirmation)}
                request={pendingConfirmation}
                onConfirm={onConfirmSearch}
                onStop={onCancel}
                disabled={confirmationDisabled}
              />
            </div>
          )}
        </div>
      </ScrollArea>
      {!pendingConfirmation && (
        <InputForm
          onSubmit={onSubmit}
          isLoading={isLoading}
          onCancel={onCancel}
          hasHistory={messages.length > 0}
          document={document}
          uploading={uploading}
          uploadError={uploadError}
          onUpload={onUpload}
          onRemoveDocument={onRemoveDocument}
          initialQuestion={initialQuestion}
          initialEffort={initialEffort}
        />
      )}
    </div>
  );
}
