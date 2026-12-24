import type { Indicator, ProfileInput, RiskComponent, ScenarioResult, ServiceState } from './api';

export const pilotLabel = 'Пилотная оценка';
export const efficiencyTitle = 'Эффективность процесса управления развитием территорий';

export function indicatorBasisLabel(indicator: Indicator) {
  const {origin} = indicator.details ?? {};
  if (indicator.is_pilot) return pilotLabel;
  if (origin === 'derived') return 'Расчёт по статистике';
  if (origin === 'published') return 'Статистика';
}

export function indicatorValue(indicator: Pick<Indicator, 'value' | 'precision'>): string {
  return indicator.value == null ? '—' : criterionValue(indicator.value,indicator.precision);
}

export function criterionValue(value: number, precision = 3) {
  if (!Number.isFinite(value)) return '—';
  if (precision>=3 && value>=0.9995 && value<1-1e-12) return '> 0,999';
  if (value !== 0 && Math.abs(value) < 0.0005) return value > 0 ? '< 0,001' : '> −0,001';
  const digits = Math.min(3, value !== 0 && Math.abs(value)<10 ** -precision ? 3 : precision);
  return new Intl.NumberFormat('ru-RU', {maximumFractionDigits:digits}).format(value);
}

export function hasSignedEffects(result:ScenarioResult) {
  const version=result.passport.building_evaluation?.spatial_version;
  return ['spatial-effects-10','spatial-effects-11','spatial-effects-12','spatial-effects-13','spatial-effects-14'].includes(version ?? '');
}

export function effectValue(value:number|null) {
  if(value==null || !Number.isFinite(value))return '—';
  if(value===0)return '0';
  if(Math.abs(value)<.001)return value>0 ? '< +0,001' : '> −0,001';
  return (value>0 ? '+' : '−')+new Intl.NumberFormat('ru-RU',{maximumFractionDigits:3}).format(Math.abs(value));
}

export function supportDelta(value:number) {
  if(Math.abs(value)<=1e-12)return criterionValue(0);
  if(Math.abs(value)<0.0005)return (value>0?'↑ ':'↓ ')+criterionValue(Math.abs(value));
  return (value>0?'+':'')+criterionValue(value);
}

export function serviceBar(input:ProfileInput, state:ServiceState) {
  const ratio=input[state];
  if (ratio==null || !Number.isFinite(ratio)) return null;
  const local=input.local;
  if (!local) return {width:100, covered:ratio*100};
  const {demand,supplied}=local[state];
  if (!(demand>0) || !Number.isFinite(supplied)) return null;
  const maxDemand=Math.max(local.baseline.demand,local.scenario.demand);
  return {width:demand/maxDemand*100, covered:ratio*100};
}

export function scorePoints(value?: number | null, detailed = false) {
  if (value == null || !Number.isFinite(value)) return '—';
  const points = value * 100;
  if (points === 0) return '0';
  if (!detailed && points > 0 && points < 0.01) return '< 0,01';
  return criterionValue(points, detailed && points < 0.01 ? 4 : 2);
}

export function hasDetails(item: RiskComponent) {
  return !!(item.components?.length || item.comparison || item.baseline_check || item.scenario_check ||
    item.achieved!=null || item.service || item.indicator_ids?.length || item.contribution!=null ||
    item.comparable && item.coverage && item.coverage.comparable < item.coverage.total);
}

export function metricTitle(metric: Pick<Indicator,'name'|'number'>): string {
  const name = metric.number && metric.name.startsWith(metric.number)
    ? metric.name.slice(metric.number.length).replace(/^[\s·:—–-]+/u, '') : metric.name;
  const title = name.replace(/[—–]/gu, '-');
  return title.charAt(0).toLocaleUpperCase('ru-RU') + title.slice(1);
}
