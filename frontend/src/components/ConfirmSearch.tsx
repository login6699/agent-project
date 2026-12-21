import { useState } from "react";
import type { FormEvent } from "react";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import type { FollowUpRequest } from "@/lib/research-trace";

interface ConfirmSearchProps {
  request: FollowUpRequest;
  onConfirm: (queries: string[]) => void;
  disabled?: boolean;
  onStop: () => void;
}

export function ConfirmSearch({ request, onConfirm, onStop, disabled = false }: ConfirmSearchProps) {
  const [queries, setQueries] = useState(request.follow_up_queries);
  const [submitted, setSubmitted] = useState(false);
  const valid = queries.length > 0 && queries.length <= 5
    && queries.every((query) => query.trim().length > 0 && query.trim().length <= 1000);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!valid || submitted || disabled) return;
    setSubmitted(true);
    onConfirm(queries.map((query) => query.trim()));
  }

  return (
    <form onSubmit={submit} className="rounded-xl border border-sky-800 bg-neutral-800 p-4 text-left text-neutral-100">
      <h2 className="text-base font-semibold">确认下一轮搜索</h2>
      {request.knowledge_gap && (
        <p className="mt-2 whitespace-pre-wrap break-words text-sm leading-relaxed text-neutral-300">
          {request.knowledge_gap}
        </p>
      )}
      <p className="mt-4 text-sm text-neutral-300">修改或删除搜索词后继续研究。</p>
      <div className="mt-3 space-y-3">
        {queries.map((query, index) => (
          <div key={index} className="flex items-start gap-2">
            <label className="min-w-0 flex-1 text-sm text-neutral-300">
              <span className="mb-1 block">搜索词 {index + 1}</span>
              <Textarea
                value={query}
                onChange={(event) => setQueries((previous) => previous.map(
                  (item, itemIndex) => itemIndex === index ? event.target.value : item,
                ))}
                disabled={submitted}
                className="max-h-40 min-h-16 w-full resize-y border-neutral-600 bg-neutral-900 text-neutral-100"
              />
            </label>
            <Button
              type="button"
              variant="ghost"
              className="mt-6 shrink-0 text-neutral-300"
              disabled={submitted || queries.length === 1}
              onClick={() => setQueries((previous) => previous.filter((_, itemIndex) => itemIndex !== index))}
              aria-label={`删除搜索词 ${index + 1}`}
            >
              删除
            </Button>
          </div>
        ))}
      </div>
      {!valid && <p role="alert" className="mt-2 text-sm text-amber-300">请保留 1 至 5 条非空搜索词，每条不超过 1000 字。</p>}
      <Button type="submit" disabled={!valid || submitted || disabled} className="mt-4 bg-blue-600 text-white hover:bg-blue-500">
        {submitted ? "正在继续…" : disabled ? "正在保存…" : "继续搜索"}
      </Button>
      <Button type="button" variant="outline" disabled={submitted || disabled} onClick={onStop} className="ml-3 mt-4">
        停止研究
      </Button>
    </form>
  );
}
