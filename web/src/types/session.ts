import type { Citation } from './document';
import type { Confidence, IterationRecord, StopReason } from './ask';

/** 会话，对应 DM-4 */
export interface Session {
  session_id: string;
  title: string | null;
  default_document_ids: string[];
  message_count: number;
  created_at?: string;
}

/** 会话列表项，对应 API-9 */
export interface SessionSummary extends Session {
  updated_at?: string;
  last_message?: string | null;
}

/** 会话消息，对应 DM-5 / API-8 */
export interface Message {
  message_id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  agent_run_id: string | null;
  confidence?: Confidence;
  citations?: Citation[];
  stop_reason?: StopReason | null;
  iteration_count?: number | null;
  iterations?: IterationRecord[];
  duration_ms?: number | null;
  token_used?: number | null;
}

/** 分页响应，对应 prd/05-api-spec.md §1.3 */
export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}
