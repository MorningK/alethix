import { useCallback, useEffect, useRef, useState } from 'react';
import { cancelAsk } from '@/api/ask';
import { askStream } from '@/api/sse';
import type { AskRequest } from '@/types/ask';
import type {
  FinalAnswerEvent,
  ResearchEvent,
  SessionTitleEvent,
  StartedEvent,
  TimelineNode,
} from '@/types/sse';

interface StreamState {
  timeline: TimelineNode[];
  running: boolean;
  error: string | null;
  finalAnswer: FinalAnswerEvent | null;
  currentQuestion: string | null;
  aborted: boolean;
}

interface AskStreamCallbacks {
  onStarted?: (event: StartedEvent) => void;
  onFinal?: (event: FinalAnswerEvent) => void;
  onTitle?: (event: SessionTitleEvent) => void;
}

/**
 * 调研流：按轮次把事件聚合为时间线节点（FE-F2-1）。
 * 中间态只存组件本地 state，final_answer 到达后再由调用方写入 Query 缓存。
 */
export function useAskStream() {
  const controllerRef = useRef<AbortController | null>(null);
  const pendingCancelRef = useRef<Promise<unknown> | null>(null);
  const lastEventIdRef = useRef<number | null>(null);
  const agentRunIdRef = useRef<string | null>(null);
  const generationRef = useRef(0);
  const [state, setState] = useState<StreamState>({
    timeline: [],
    running: false,
    error: null,
    finalAnswer: null,
    currentQuestion: null,
    aborted: false,
  });

  const stop = useCallback(() => {
    generationRef.current += 1;
    const agentRunId = agentRunIdRef.current;
    const controller = controllerRef.current;
    agentRunIdRef.current = null;

    // UI 立即响应，不等待取消请求完成；controller 保留到取消结束后再由 finally 清理。
    setState((prev) => ({ ...prev, running: false, aborted: true }));

    const request: Promise<unknown> = agentRunId
      ? cancelAsk(agentRunId).catch((error: unknown) => {
          console.warn('[ask] 取消请求失败', error);
        })
      : Promise.resolve();
    const pending = request.finally(() => {
      controller?.abort();
      if (controllerRef.current === controller) controllerRef.current = null;
      if (pendingCancelRef.current === pending) pendingCancelRef.current = null;
    });
    pendingCancelRef.current = pending;
  }, []);

  const start = useCallback((payload: AskRequest, callbacks: AskStreamCallbacks = {}) => {
    generationRef.current += 1;
    const generation = generationRef.current;
    const pending = pendingCancelRef.current;

    const openStream = () => {
      if (generation !== generationRef.current) return;
      controllerRef.current?.abort();
      lastEventIdRef.current = null;
      agentRunIdRef.current = null;
      setState({
        timeline: [],
        running: true,
        error: null,
        finalAnswer: null,
        currentQuestion: payload.question,
        aborted: false,
      });

      controllerRef.current = askStream(payload, {
        onEvent: (event: ResearchEvent, eventId?: number) => {
          if (generation !== generationRef.current) return;
          if (eventId) lastEventIdRef.current = eventId;

          if (event.type === 'started') {
            agentRunIdRef.current = event.agent_run_id;
            callbacks.onStarted?.(event);
            return;
          }

          if (event.type === 'session_title') {
            callbacks.onTitle?.(event);
            return;
          }

          if (event.type === 'error') {
            setState((prev) => ({ ...prev, running: false, error: event.message }));
            return;
          }

          if (event.type === 'iteration') {
            setState((prev) => ({
              ...prev,
              timeline: [
                ...prev.timeline,
                {
                  iteration: event.iteration,
                  queries: event.queries,
                  loading: true,
                },
              ],
            }));
            return;
          }

          if (event.type === 'retrieved' || event.type === 'reasoning') {
            setState((prev) => {
              const last = prev.timeline[prev.timeline.length - 1];
              if (!last) return prev;
              const merged: TimelineNode =
                event.type === 'retrieved'
                  ? {
                      ...last,
                      retrieved_chunk_count: event.retrieved_chunk_count,
                      new_chunk_count: event.new_chunk_count,
                      max_score: event.max_score,
                      neighbor_chunk_count: event.neighbor_chunk_count ?? 0,
                    }
                  : {
                      ...last,
                      decision: event.decision,
                      reason: event.reason,
                      missing_information: event.missing_information,
                      findings_count: event.findings_count,
                      conflicts_count: event.conflicts_count,
                      loading: false,
                    };
              return { ...prev, timeline: [...prev.timeline.slice(0, -1), merged] };
            });
            return;
          }

          if (event.type === 'final_answer') {
            setState((prev) => ({
              ...prev,
              running: false,
              finalAnswer: event,
              timeline: prev.timeline.map((node) => ({ ...node, loading: false })),
            }));
            callbacks.onFinal?.(event);
          }
        },
        onError: (message) => {
          if (generation !== generationRef.current) return;
          setState((prev) => ({ ...prev, running: false, error: message }));
        },
        onClose: () => {
          if (generation !== generationRef.current) return;
          setState((prev) => ({
            ...prev,
            running: false,
            aborted: prev.running && !prev.finalAnswer && !prev.error,
          }));
        },
      });
    };

    // 同会话刚停止时等待取消完成并断开旧流，再提交新问题，避免撞上会话锁。
    if (pending) {
      void pending.then(openStream);
      return;
    }
    openStream();
  }, []);

  const reset = useCallback(() => {
    generationRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    pendingCancelRef.current = null;
    lastEventIdRef.current = null;
    agentRunIdRef.current = null;
    setState({
      timeline: [],
      running: false,
      error: null,
      finalAnswer: null,
      currentQuestion: null,
      aborted: false,
    });
  }, []);

  const settle = useCallback(() => {
    setState((prev) => ({
      ...prev,
      running: false,
      finalAnswer: null,
      currentQuestion: null,
    }));
  }, []);

  useEffect(() => () => controllerRef.current?.abort(), []);

  return { ...state, start, stop, reset, settle };
}
