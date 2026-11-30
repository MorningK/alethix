/** 错误码 → 中文提示映射，错误码定义见 prd/05-api-spec.md §5 */
const messages: Record<string, string> = {
  '4001001': '文档相关请求参数有误，请检查后重试',
  '4001002': '未选择要上传的文件',
  '4001003': '不支持的文件类型，或文件超过大小限制',
  '4001004': '文档已损坏、为空或为扫描件，未能提取到可检索的文本',
  '4001005': '文档数量已达上限',
  '4003001': '所选文档中包含无权访问的文档，请重新选择',
  '4003002': '所选文档尚未处理完成，请等待其就绪后再提问',
  '4003003': '单次最多选择 20 篇文档',
  '4003004': '调研轮次设置超出允许范围',
  '4003005': '问题不能为空，且不超过 2000 字符',
  '4004001': '会话参数有误',
  '4010001': '身份校验失败，缺少用户标识',
  '4041001': '文档不存在或已删除',
  '4044001': '会话不存在或已删除',
  '4091002': '文档正在处理中，请等待处理完成后再删除',
  '5003001': '回答生成失败，请稍后重试',
  '5003002': '答案生成失败，请稍后重试',
  '5009001': '内部服务错误',
  '5032001': '模型服务暂时不可用，请稍后重试',
  '5032002': '检索服务暂时不可用，请稍后重试',
};

export function toUserMessage(
  code: string,
  fallback?: string,
  details?: Record<string, unknown>,
): string {
  if (code === '4002001') {
    const seconds = Number(details?.retry_after ?? details?.retryAfter);
    return Number.isFinite(seconds) && seconds > 0
      ? `操作过于频繁，请 ${Math.ceil(seconds)} 秒后重试`
      : '操作过于频繁，请稍后再试';
  }
  const base = messages[code] ?? fallback ?? '请求失败，请稍后重试';
  const traceId = details?.trace_id;
  return traceId ? `${base}（trace: ${String(traceId).slice(0, 8)}…）` : base;
}
