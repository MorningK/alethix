import { useCallback, useEffect, useRef, useState } from 'react';
import { askStream } from '@/api/sse';
import type { AskRequest } from '@/types/ask';
import type { FinalAnswerEvent, ResearchEvent, TimelineNode } from '@/types/sse';

interface StreamState {
  timeline: TimelineNode[];
  running: boolean;
  error: string | null;
  finalAnswer: FinalAnswerEvent | null;
  currentQuestion: string | null;
  aborted: boolean;
}

/**
 * 调研流：按轮次把事件聚合为时间线节点（FE-F2-1）。
 * 中间态只存组件本地 state，final_answer 到达后再由调用方写入 Query 缓存。
 */
export function useAskStream() {
  const controllerRef = useRef<AbortController | null>(null);
  const lastEventIdRef = useRef<number | null>(null);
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
    controllerRef.current?.abort();
    controllerRef.current = null;
    setState((prev) => ({ ...prev, running: false, aborted: true, currentQuestion: null }));
  }, []);

  const start = useCallback((payload: AskRequest, onFinal?: (event: FinalAnswerEvent) => void) => {
    generationRef.current += 1;
    const generation = generationRef.current;
    controllerRef.current?.abort();
    lastEventIdRef.current = null;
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

        if (event.type === 'error') {
          setState((prev) => ({
            ...prev,
            running: false,
            error: event.message,
            currentQuestion: null,
          }));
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
          onFinal?.(event);
        }
      },
      onError: (message) => {
        if (generation !== generationRef.current) return;
        setState((prev) => ({
          ...prev,
          running: false,
          error: message,
          currentQuestion: null,
        }));
      },
      onClose: () => {
        if (generation !== generationRef.current) return;
        setState((prev) => {
          const aborted = prev.running && !prev.finalAnswer && !prev.error;
          return {
            ...prev,
            running: false,
            aborted,
            currentQuestion: aborted ? null : prev.currentQuestion,
          };
        });
      },
    });
  }, []);

  const reset = useCallback(() => {
    generationRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    lastEventIdRef.current = null;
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
