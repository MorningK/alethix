import { useState } from 'react';
import { Alert, Typography } from 'antd';
import { ThoughtChain } from '@ant-design/x';
import type { ResearchChainItem, ResearchStep, ResearchStepState } from '@/utils/chatAdapters';

const { Paragraph, Text } = Typography;

const STEP_STATE_LABEL: Record<ResearchStepState, string> = {
  done: '已完成',
  active: '进行中',
  pending: '待执行',
};

interface ResearchRoundStepsProps {
  steps: ResearchStep[];
}

function ExpandableText({ value, rows }: { value: string; rows: number }) {
  return (
    <Paragraph
      className="research-step__text"
      ellipsis={{ rows, expandable: true, symbol: '展开', defaultExpanded: false }}
    >
      {value}
    </Paragraph>
  );
}

function ResearchRoundSteps({ steps }: ResearchRoundStepsProps) {
  return (
    <ol className="research-steps">
      {steps.map((step, index) => (
        <li key={step.key} className={`research-step research-step--${step.state}`}>
          <span className="research-step__index" aria-hidden="true">
            {index + 1}
          </span>
          <div className="research-step__main">
            <div className="research-step__head">
              <Text strong className="research-step__title">
                {step.title}
              </Text>
              <span className="research-step__state">{STEP_STATE_LABEL[step.state]}</span>
            </div>

            {step.queries && (
              <ul className="research-step__queries">
                {step.queries.length > 0 ? (
                  step.queries.map((query, queryIndex) => (
                    <li key={`${query}-${queryIndex}`}>{query}</li>
                  ))
                ) : (
                  <li className="research-step__empty">未生成新查询</li>
                )}
              </ul>
            )}

            {step.metrics && step.metrics.length > 0 && (
              <div className="research-step__metrics">
                {step.metrics.map((metric) => (
                  <span key={metric} className="research-step__metric">
                    {metric}
                  </span>
                ))}
              </div>
            )}

            {step.decision && (
              <div className={`research-step__decision research-step__decision--${step.decision}`}>
                {step.decision === 'continue' ? '继续检索' : '准备作答'}
              </div>
            )}

            {step.reason && <ExpandableText value={step.reason} rows={3} />}

            {step.missing && (
              <div className="research-step__missing">
                <Text type="secondary" className="research-step__label">
                  缺口说明
                </Text>
                <ExpandableText value={step.missing} rows={2} />
              </div>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}

interface ResearchChainProps {
  items: ResearchChainItem[];
  emptyText?: string;
}

/** 调研过程：把逐轮事件映射为可折叠的思维链节点，节点内按步骤展示决策过程。 */
export function ResearchChain({
  items,
  emptyText = '发起提问后，每一轮的查询、召回与判断会在这里逐步呈现。',
}: ResearchChainProps) {
  const [collapsedKeys, setCollapsedKeys] = useState<string[]>([]);

  const keys = items.map((item) => item.key);
  const expandedKeys = keys.filter((key) => !collapsedKeys.includes(key));
  const handleExpand = (nextExpandedKeys: string[]) => {
    setCollapsedKeys(keys.filter((key) => !nextExpandedKeys.includes(key)));
  };

  if (items.length === 0) {
    return <Alert type="info" showIcon title="调研过程尚未开始" description={emptyText} />;
  }

  const chainItems = items.map(({ steps, ...item }) => ({
    ...item,
    content: <ResearchRoundSteps steps={steps} />,
  }));

  return (
    <div className="paper-research-chain flex flex-col gap-2">
      <Typography.Text type="secondary" className="text-xs">
        按步骤查看每一轮的查询、召回与决策动向
      </Typography.Text>
      <ThoughtChain
        items={chainItems}
        classNames={{ itemContent: 'research-chain-content' }}
        line="solid"
        expandedKeys={expandedKeys}
        onExpand={handleExpand}
      />
    </div>
  );
}
