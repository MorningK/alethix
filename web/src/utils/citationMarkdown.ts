import type { MarkedExtension } from 'marked';
import type { Citation } from '@/types/document';

const CHUNK_ID_PATTERN = /^\[chunk_id:\s*([^\]]+?)\s*\]/;
const SAFE_BR_PATTERN = /^<br\s*\/?>$/i;

/**
 * 在 escapeRawHtml 开启时只放行纯粹的 <br>。
 * 其它 HTML 返回 false，交回 XMarkdown 内置 renderer 转义。
 */
export const SAFE_HTML_BREAK_CONFIG: MarkedExtension = {
  renderer: {
    html(token: { raw?: string; text?: string }) {
      const raw = (token.raw ?? token.text ?? '').trim();
      return SAFE_BR_PATTERN.test(raw) ? '<br>' : false;
    },
  },
};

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
