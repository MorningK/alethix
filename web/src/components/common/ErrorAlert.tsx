import { Alert, Button, Collapse, Typography } from 'antd';

interface ErrorAlertProps {
  message: string | null;
  onClose: () => void;
  onRetry?: () => void;
  traceId?: string;
}

export function ErrorAlert({ message, onClose, onRetry, traceId }: ErrorAlertProps) {
  if (!message) return null;
  return (
    <Alert
      type="error"
      showIcon
      message={message}
      description={
        traceId ? (
          <Collapse
            ghost
            size="small"
            items={[
              {
                key: 'trace',
                label: '查看 trace_id',
                children: (
                  <Typography.Text code copyable={{ text: traceId }} className="text-xs break-all">
                    {traceId}
                  </Typography.Text>
                ),
              },
            ]}
          />
        ) : undefined
      }
      action={
        <div className="flex items-center gap-1">
          {onRetry && (
            <Button type="link" size="small" onClick={onRetry}>
              重试
            </Button>
          )}
          <Button type="text" size="small" onClick={onClose}>
            关闭
          </Button>
        </div>
      }
    />
  );
}
