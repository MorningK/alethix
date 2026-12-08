import { Typography } from 'antd';
import { Prompts, Welcome } from '@ant-design/x';
import { RECOMMENDED_PROMPTS } from '@/utils/chatAdapters';

interface ChatEmptyStateProps {
  onPick: (description: string) => void;
}

/** 空会话引导：在问答内容区居中展示欢迎语与推荐问题。 */
export function ChatEmptyState({ onPick }: ChatEmptyStateProps) {
  return (
    <div className="box-border flex h-full min-h-0 overflow-auto p-4">
      <div className="m-auto flex w-full max-w-3xl flex-col items-center gap-3">
        <Welcome
          title="基于文档开始调研"
          description="输入问题后，系统会逐轮检索证据并给出可核验的结论；也可以从下方推荐问题开始。"
          variant="borderless"
        />
        <Prompts
          items={RECOMMENDED_PROMPTS.map((item) => ({
            key: item.key,
            label: item.label,
            description: item.description,
          }))}
          wrap
          onItemClick={({ data }) => onPick(String(data.description ?? ''))}
        />
        <Typography.Text type="secondary" className="text-xs">
          推荐问题点击后填入输入框，确认后即可发起调研
        </Typography.Text>
      </div>
    </div>
  );
}
