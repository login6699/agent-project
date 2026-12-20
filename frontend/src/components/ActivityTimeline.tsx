import { Brain, Check, ChevronDown, Loader2, Search } from "lucide-react";
import type { ResearchTrace } from "@/lib/research-trace";

const decisionLabels = {
  continue_search: "资料不足，继续搜索",
  enough_evidence: "已有足够资料，生成报告",
  round_limit: "达到研究轮数上限，使用已有资料生成报告",
  no_follow_up: "没有可用的后续搜索词，使用已有资料生成报告",
};

interface ActivityTimelineProps {
  trace: ResearchTrace;
  isLoading: boolean;
  isPaused?: boolean;
}

export function ActivityTimeline({ trace, isLoading, isPaused = false }: ActivityTimelineProps) {
  const { rounds, finalized } = trace;

  return (
    <details
      open={isLoading || isPaused || undefined}
      className="group/trace w-full rounded-xl border border-neutral-600 bg-neutral-800 text-sm"
    >
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 rounded-xl px-4 py-2.5 text-neutral-100 focus-visible:outline-2 focus-visible:outline-sky-400 [&::-webkit-details-marker]:hidden">
        {isLoading && !finalized ? (
          <Loader2 aria-hidden="true" className="size-4 shrink-0 animate-spin text-sky-300" />
        ) : (
          <Search aria-hidden="true" className="size-4 shrink-0 text-sky-300" />
        )}
        <span className="font-medium">研究轨迹</span>
        {rounds.length > 0 && (
          <span className="text-xs tabular-nums text-neutral-400">{rounds.length} 轮</span>
        )}
        <ChevronDown aria-hidden="true" className="ml-auto size-4 shrink-0 text-neutral-400 group-open/trace:rotate-180" />
      </summary>
      <div className="max-h-[28rem] overflow-y-auto border-t border-neutral-700 px-4 py-3">
        {trace.documentSources !== undefined && (
          <p className="mb-3 text-neutral-300">文档检索：找到 {trace.documentSources} 个相关片段</p>
        )}
        {rounds.length === 0 && <p className="text-neutral-400">正在生成搜索词…</p>}
        <ol className="space-y-4">
          {rounds.map((round, roundIndex) => {
            const pendingQueries = round.reflection ? [] : round.plannedQueries.filter(
              (query) => !round.searches.some((search) => search.query === query),
            );
            const decision = round.reflection?.decision;
            const knowledgeGap = round.reflection?.knowledgeGap;
            const decisionLabel = decision && Object.prototype.hasOwnProperty.call(decisionLabels, decision)
              ? decisionLabels[decision]
              : "已评估搜索结果";
            return (
              <li key={roundIndex} className="border-l border-neutral-600 pl-3">
                <p className="mb-2 font-medium text-neutral-100">第 {roundIndex + 1} 轮</p>
                <ul className="space-y-2">
                  {round.searches.map((search, searchIndex) => (
                    <li key={searchIndex} className="flex items-start gap-2 text-neutral-200">
                      <Search aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-neutral-400" />
                      <span className="min-w-0 flex-1 break-words">
                        {search.query ?? "搜索结果"}
                        {search.error && <span className="mt-1 block text-xs text-amber-300">{search.error}</span>}
                      </span>
                      {search.sourceCount !== undefined && (
                        <span className="shrink-0 text-xs tabular-nums text-neutral-400">{search.sourceCount} 条来源</span>
                      )}
                    </li>
                  ))}
                  {pendingQueries.map((query, queryIndex) => (
                    <li key={queryIndex} className="flex items-start gap-2 text-neutral-300">
                      <Search aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-neutral-400" />
                      <span className="min-w-0 flex-1 break-words">{query}</span>
                      <span className="shrink-0 text-xs text-neutral-400">{isPaused ? "等待确认" : "搜索中"}</span>
                    </li>
                  ))}
                </ul>
                {round.reflection && (
                  <div className="mt-2.5 flex items-start gap-2 rounded-md bg-neutral-900/60 px-2.5 py-2">
                    <Brain aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-sky-300" />
                    <div className="min-w-0 break-words">
                      <p className="font-medium text-neutral-100">{decisionLabel}</p>
                      {knowledgeGap && (
                        <p className="mt-1 text-xs leading-relaxed text-neutral-300">{knowledgeGap}</p>
                      )}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ol>
        {finalized && (
          <p className="mt-3 flex items-center gap-2 text-xs text-emerald-300">
            <Check aria-hidden="true" className="size-4 shrink-0" /> 报告已生成
          </p>
        )}
      </div>
    </details>
  );
}
