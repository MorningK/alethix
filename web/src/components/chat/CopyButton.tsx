import { App, Button, Tooltip } from 'antd';
import { Copy, ListTree, Pencil } from 'lucide-react';

interface CopyButtonProps {
  text: string;
  disabled?: boolean;
  label?: string;
}

async function writeClipboard(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }

  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  textarea.select();
  const copied = document.execCommand('copy');
  document.body.removeChild(textarea);
  if (!copied) throw new Error('copy command failed');
}

interface EditButtonProps {
  onClick: () => void;
  label?: string;
  disabled?: boolean;
}

interface ResearchButtonProps {
  active?: boolean;
  onClick: () => void;
  label?: string;
}

/** 回答气泡上的调研过程入口：图标按钮，选中态标识当前回放的 run。 */
export function ResearchButton({
  active = false,
  onClick,
  label = '查看调研过程',
}: ResearchButtonProps) {
  return (
    <Tooltip title={label}>
      <span className="paper-copy-wrap">
        <Button
          type="text"
          size="small"
          aria-label={label}
          aria-pressed={active}
          icon={<ListTree size={13} />}
          className={`paper-action-icon-button paper-research-button${
            active ? ' paper-research-button--active' : ''
          }`}
          onClick={(event) => {
            event.stopPropagation();
            onClick();
          }}
        />
      </span>
    </Tooltip>
  );
}

/** 提问气泡上的编辑入口：图标按钮，文案通过 Tooltip 与 aria-label 提供。 */
export function EditButton({ onClick, label = '编辑提问', disabled = false }: EditButtonProps) {
  return (
    <Tooltip title={label}>
      <span className="paper-copy-wrap">
        <Button
          type="text"
          size="small"
          disabled={disabled}
          aria-label={label}
          icon={<Pencil size={13} />}
          className="paper-action-icon-button paper-edit-button"
          onClick={(event) => {
            event.stopPropagation();
            onClick();
          }}
        />
      </span>
    </Tooltip>
  );
}

/** 通用复制按钮：优先使用 Clipboard API，失败时降级到 execCommand。 */
export function CopyButton({ text, disabled = false, label = '复制' }: CopyButtonProps) {
  const { message } = App.useApp();

  return (
    <Tooltip title={label}>
      <span className="paper-copy-wrap">
        <Button
          type="text"
          size="small"
          disabled={disabled || !text}
          aria-label={label}
          icon={<Copy size={13} />}
          className="paper-action-icon-button paper-copy-button"
          onClick={async (event) => {
            event.stopPropagation();
            try {
              await writeClipboard(text);
              message.success('已复制');
            } catch {
              message.error('复制失败，请手动选择文本复制');
            }
          }}
        />
      </span>
    </Tooltip>
  );
}
