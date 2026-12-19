import type { RiskGroup } from './api';

export const number = (value: unknown, digits = 0): string =>
  typeof value === 'number' && Number.isFinite(value)
    ? new Intl.NumberFormat('ru-RU', { maximumFractionDigits: Math.min(3,digits) }).format(value)
    : '—';

export const percent = (value: unknown): string =>
  typeof value === 'number' && Number.isFinite(value) ? `${number(value * 100, 1)} %` : '—';

export function millions(rubles: unknown, signed = false) {
  if (typeof rubles !== 'number' || !Number.isFinite(rubles)) return '—';
  const amount = rubles / 1_000_000;
  if (amount !== 0 && Math.abs(amount) < 0.0005) return amount < 0 ? '> −0,001' : '< 0,001';
  return (signed && amount > 0 ? '+' : '') + number(amount, Math.abs(amount) < 0.01 ? 3 : 2);
}

export function criterionFacts(group: RiskGroup) {
  const {occupation, damage_parts, outside_eligible_m2, parks} = group;
  const damage = group.damage_estimate ? 'Прирост нагрузки' : 'Ущерб';
  const unit = group.damage_estimate ? 'усл. м²' : group.components?.find(row=>row.id==='expected_damage')?.unit;
  const rows: [string, number | undefined | null][] = [
    ['Занято впервые, м²', occupation?.new_m2 ?? parks?.new_m2],
    ['Освобождено, м²', occupation?.released_m2],
    ['Изменено за пределами доступных участков, м²', outside_eligible_m2],
    [`${damage} в проекте${unit ? ', '+unit : ''}`, damage_parts?.project],
    [`${damage} у соседей${unit ? ', '+unit : ''}`, damage_parts?.neighbors],
  ];
  return rows.flatMap(([label, value]) => value == null ? [] : [{key: label, label, children: number(value, 2)}]);
}

export const dateTime = (value: string): string => {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' }).format(date);
};
