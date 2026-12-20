type ResearchDecision =
  | "continue_search"
  | "enough_evidence"
  | "round_limit"
  | "no_follow_up";

export interface FollowUpRequest {
  knowledge_gap: string;
  follow_up_queries: string[];
}

export function isFollowUpRequest(value: unknown): value is FollowUpRequest {
  if (typeof value !== "object" || value === null) return false;
  const request = value as Record<string, unknown>;
  return typeof request.knowledge_gap === "string"
    && Array.isArray(request.follow_up_queries)
    && request.follow_up_queries.length > 0
    && request.follow_up_queries.every((query: unknown) => typeof query === "string");
}

type ReflectionUpdate = {
  research_decision?: ResearchDecision;
  knowledge_gap?: string | null;
  follow_up_queries?: string[] | null;
};

export type ResearchUpdate = {
  retrieve_document?: { sources_gathered?: { value: string }[] | null };
  generate_query?: { planned_queries?: string[] | null; search_query?: string[] | null };
  confirm_follow_up_queries?: { follow_up_queries?: string[] | null };
  web_research?: {
    search_query?: string[] | null;
    sources_gathered?: { value: string }[] | null;
    search_errors?: string[] | null;
  };
  reflection?: ReflectionUpdate;
  finalize_answer?: object;
};

type ResearchRound = {
  plannedQueries: string[];
  searches: { query?: string; sourceCount?: number; error?: string }[];
  reflection?: { decision?: ResearchDecision; knowledgeGap?: string };
};

export type ResearchTrace = {
  rounds: ResearchRound[];
  finalized: boolean;
  documentSources?: number;
};

export const emptyResearchTrace: ResearchTrace = { rounds: [], finalized: false };

export function confirmResearchQueries(trace: ResearchTrace, queries: string[]): ResearchTrace {
  const lastRound = trace.rounds.at(-1);
  if (!lastRound || lastRound.reflection) return trace;
  return {
    ...trace,
    rounds: [...trace.rounds.slice(0, -1), { ...lastRound, plannedQueries: queries }],
  };
}

function readQueries(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (query): query is string => typeof query === "string" && Boolean(query.trim()),
  );
}

export function updateResearchTrace(
  trace: ResearchTrace,
  event: ResearchUpdate,
): ResearchTrace {
  if (event.retrieve_document) {
    const sources = event.retrieve_document.sources_gathered;
    return Array.isArray(sources) ? { ...trace, documentSources: sources.length } : trace;
  }
  if (event.generate_query) {
    const plannedQueries = readQueries(
      event.generate_query.planned_queries ?? event.generate_query.search_query,
    );
    return {
      ...trace,
      rounds: [{ plannedQueries, searches: [] }],
      finalized: false,
    };
  }

  if (event.confirm_follow_up_queries) {
    return confirmResearchQueries(trace, readQueries(event.confirm_follow_up_queries.follow_up_queries));
  }

  const round = trace.rounds.at(-1) ?? { plannedQueries: [], searches: [] };
  const previousRounds = trace.rounds.slice(0, -1);
  if (event.web_research) {
    const { search_query, sources_gathered, search_errors } = event.web_research;
    const search = {
      query: readQueries(search_query)[0],
      sourceCount: Array.isArray(sources_gathered) ? sources_gathered.length : undefined,
      error: Array.isArray(search_errors) ? search_errors[0] : undefined,
    };
    if (round.reflection) {
      return {
        ...trace,
        rounds: [...trace.rounds, { plannedQueries: [], searches: [search] }],
      };
    }
    return {
      ...trace,
      rounds: [...previousRounds, { ...round, searches: [...round.searches, search] }],
    };
  }

  if (event.reflection) {
    const { research_decision, knowledge_gap, follow_up_queries } = event.reflection;
    const reflection = {
      decision: research_decision,
      knowledgeGap: typeof knowledge_gap === "string" ? knowledge_gap.trim() : undefined,
    };
    const rounds = [...previousRounds, { ...round, reflection }];
    if (reflection.decision === "continue_search") {
      rounds.push({ plannedQueries: readQueries(follow_up_queries), searches: [] });
    }
    return { ...trace, rounds };
  }

  return event.finalize_answer ? { ...trace, finalized: true } : trace;
}
