import type { ComponentProps } from '@ant-design/x-markdown';

/** 正文中的数字引用标号，点击后打开对应引用详情。 */
export function CitationRef({ domNode, onOpen: onOpenProp }: ComponentProps) {
  const onOpen = onOpenProp as ((citationIndex: number) => void) | undefined;
  const attribs = 'attribs' in domNode ? domNode.attribs : undefined;
  const parsedIndex = Number.parseInt(String(attribs?.['citation-index'] ?? '-1'), 10);
  const citationIndex = Number.isInteger(parsedIndex) ? parsedIndex : -1;
  const label = citationIndex >= 0 ? citationIndex + 1 : '?';

  return (
    <button
      type="button"
      className="paper-citation-ref mx-0.5 inline-flex cursor-pointer items-center rounded-full px-1.5 py-0.5 align-baseline text-xs leading-none font-semibold"
      onClick={() => onOpen?.(citationIndex)}
      title={citationIndex >= 0 ? `查看引用 ${label}` : '未找到引用详情'}
    >
      [{label}]
    </button>
  );
}
