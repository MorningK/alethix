import dayjs from 'dayjs';

export function formatFileSize(bytes?: number): string {
  if (bytes === undefined || bytes === null) return '-';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function formatTime(value?: string): string {
  if (!value) return '-';
  return dayjs(value).format('YYYY-MM-DD HH:mm');
}

export function formatDuration(ms?: number): string {
  if (ms === undefined || ms === null) return '-';
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

export function formatDurationAsMinutesSeconds(ms?: number | null): string {
  if (ms === undefined || ms === null) return '-';
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes === 0) return `${seconds} 秒`;
  return `${minutes} 分 ${seconds} 秒`;
}

function compactNumber(value: number): string {
  return value.toFixed(1).replace(/\.0$/, '');
}

export function formatTokenCount(tokens?: number | null): string {
  if (tokens === undefined || tokens === null) return '-';
  if (tokens < 1000) return `${tokens}`;
  if (tokens < 1_000_000) return `${compactNumber(tokens / 1000)}K`;
  return `${compactNumber(tokens / 1_000_000)}M`;
}
