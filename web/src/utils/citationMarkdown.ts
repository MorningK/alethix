import type { MarkedExtension } from 'marked';
import type { Citation } from '@/types/document';

const CHUNK_ID_PATTERN = /^\[chunk_id:\s*([^\]]+?)\s*\]/;

/** 将回答正文中的 chunk_id 标记转换为安全的数字引用标号。 */
export function createCitationMarkdownExtension(citations: Citation[]): MarkedExtension {
  const indexByChunkId = new Map(citations.map((citation, index) => [citation.chunk_id, index]));

  return {
    extensions: [
      {
        name: 'citationRef',
        level: 'inline',
        start(source: string) {
          return source.indexOf('[chunk_id:');
        },
        tokenizer(source: string) {
          const match = CHUNK_ID_PATTERN.exec(source);
          if (!match) return undefined;
          const citationIndex = indexByChunkId.get(match[1]) ?? -1;
          return {
            type: 'citationRef',
            raw: match[0],
            text: match[0],
            citationIndex,
          };
        },
        renderer(token: { citationIndex: number }) {
          return `<citation-ref citation-index="${token.citationIndex}"></citation-ref>`;
        },
      },
    ],
  } as unknown as MarkedExtension;
}
