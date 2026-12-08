import { Sender } from '@ant-design/x';

interface ChatComposerProps {
  value: string;
  running: boolean;
  disabled?: boolean;
  onChange: (value: string) => void;
  onSubmit: (question: string) => void;
  onCancel: () => void;
}

/** 输入区：Sender 承载提问与停止，始终固定在问答面板底部。 */
export function ChatComposer({
  value,
  running,
  disabled = false,
  onChange,
  onSubmit,
  onCancel,
}: ChatComposerProps) {
  return (
    <Sender
      className="paper-composer"
      value={value}
      onChange={onChange}
      loading={running}
      disabled={disabled}
      submitType="enter"
      autoSize={{ minRows: 1, maxRows: 6 }}
      placeholder="例如：结合所选文档，说明项目面临的主要合规风险及依据"
      onSubmit={(message) => {
        const question = message.trim();
        if (question) onSubmit(question);
      }}
      onCancel={onCancel}
    />
  );
}
