import { useQuery } from '@tanstack/react-query';
import { getCitationChunk } from '@/api/chunks';
import { ApiError } from '@/api/http';
import { toUserMessage } from '@/utils/errorMessages';

interface UseCitationChunkParams {
  documentId?: string;
  chunkId?: string;
  enabled: boolean;
}

/** 按需加载引用对应的完整切片；接口不可用时返回降级标记。 */
export function useCitationChunk({ documentId, chunkId, enabled }: UseCitationChunkParams) {
  const query = useQuery({
    queryKey: ['citation-chunk', documentId, chunkId],
    queryFn: () => getCitationChunk(documentId!, chunkId!),
    enabled: enabled && Boolean(documentId && chunkId),
    staleTime: 5 * 60_000,
    retry: 1,
  });

  const apiError = query.error instanceof ApiError ? query.error : null;
  const fallback = Boolean(
    apiError && (apiError.status === 404 || apiError.status === 501 || apiError.code === 'UNKNOWN'),
  );
  const message = apiError
    ? toUserMessage(apiError.code, apiError.message, apiError.details)
    : null;

  return {
    data: query.data ?? null,
    loading: query.isPending || (query.isFetching && !query.data),
    error: fallback ? null : message,
    traceId: fallback ? undefined : apiError?.traceId,
    fallback,
    refetch: query.refetch,
  };
}
