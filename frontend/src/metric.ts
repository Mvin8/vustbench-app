import type { Indicator } from './api';

export const syntheticInputsLabel = 'Синтетические данные';

export function provenanceLabel(indicator: Indicator): string | undefined {
  if (indicator.is_synthetic) return syntheticInputsLabel;
  if (indicator.is_test_method) return 'Тестовая методика';
}

export function indicatorValue(indicator: Pick<Indicator, 'value' | 'precision'>): string {
  return indicator.value === null ? '—' : new Intl.NumberFormat('ru-RU', {
    minimumFractionDigits: indicator.precision,
    maximumFractionDigits: indicator.precision,
  }).format(indicator.value);
}

export const weightValue = (value: number) => new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 3}).format(value);

export function criterionValue(value: number, precision = 3) {
  const options: Intl.NumberFormatOptions = value !== 0 && Math.abs(value) < 10 ** -precision
    ? { maximumSignificantDigits: 3 }
    : { minimumFractionDigits: precision, maximumFractionDigits: precision };
  return new Intl.NumberFormat('ru-RU', options).format(value);
}

export function metricTitle(metric: Pick<Indicator,'name'|'number'>): string {
  const name = metric.number && metric.name.startsWith(metric.number)
    ? metric.name.slice(metric.number.length).replace(/^[\s·:—–-]+/u, '') : metric.name;
  const title = name.replace(/[—–]/gu, '-');
  return title.charAt(0).toLocaleUpperCase('ru-RU') + title.slice(1);
}
