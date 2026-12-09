import { http } from './http';
import type { CitationChunkDetail } from '@/types/document';

/** API-11：按需获取完整切片正文。 */
export async function getCitationChunk(documentId: string, chunkId: string) {
  const { data } = await http.get<CitationChunkDetail>(
    `/documents/${encodeURIComponent(documentId)}/chunks/${encodeURIComponent(chunkId)}`,
  );
  return data;
}
