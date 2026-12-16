import { http } from './http';
import type { AskRequest, AskResponse, CancelAskResponse } from '@/types/ask';

/** API-6 同步问答（SSE 不可用时的兜底） */
export async function askSync(payload: AskRequest) {
  const { data } = await http.post<AskResponse>('/ask', payload);
  return data;
}

/** API-7b 主动取消流式问答；错误交由 http 拦截器统一处理。 */
export async function cancelAsk(agentRunId: string) {
  const { data } = await http.post<CancelAskResponse>(`/ask/${agentRunId}/cancel`);
  return data;
}
