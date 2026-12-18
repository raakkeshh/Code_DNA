interface StatusBadgeProps {
  tone: 'neutral' | 'success' | 'warning' | 'danger';
  label: string;
}

const TONE_MAP: Record<StatusBadgeProps['tone'], string> = {
  neutral: 'border-border bg-canvas text-muted',
  success: 'border-[#BDD8CA] bg-[#EEF6F2] text-success',
  warning: 'border-[#E6CFA8] bg-[#FAF3E6] text-warning',
  danger: 'border-[#E8C4C1] bg-[#FBF0EF] text-danger',
};

export function StatusBadge({ tone, label }: StatusBadgeProps) {
  return (
    <span
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-medium leading-4 ${TONE_MAP[tone]}`}
    >
      {label}
    </span>
  );
}

export function toneForSeverity(level: string | null | undefined): StatusBadgeProps['tone'] {
  const low = (level || '').toLowerCase();
  if (low === 'critical' || low === 'high' || low === 'failed' || low === 'danger') return 'danger';
  if (low === 'medium' || low === 'moderate' || low === 'warning' || low === 'analyzing' || low === 'partial') {
    return 'warning';
  }
  if (low === 'ready' || low === 'completed' || low === 'success' || low === 'low' || low === 'verified') {
    return 'success';
  }
  return 'neutral';
}
