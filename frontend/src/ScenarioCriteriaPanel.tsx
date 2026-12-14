import { useState } from 'react';
import { Breadcrumb, Button, Card, Collapse, Descriptions, Empty, Progress, Segmented, Space, Tag, Typography } from 'antd';
import { ArrowLeftOutlined, ArrowRightOutlined, DownloadOutlined, EyeOutlined } from '@ant-design/icons';
import { scenarioDownload, scenarioStates } from './api';
import type { Indicator, RiskComponent, RiskGroup, ScenarioResult, ScenarioState } from './api';
import { criterionValue, indicatorValue, syntheticInputsLabel, weightValue } from './metric';
import { number } from './format';
import SupportProfile from './SupportProfile';

const labels: Record<string, string> = {
  type: 'Правило', threshold: 'Порог', scale: 'Шкала отклонения', horizon: 'Горизонт',
  limit: 'Предел', unit: 'Единица измерения', numerator: 'Числитель', denominator: 'Знаменатель',
  threshold_minutes: 'Норматив времени, мин', sign: 'Знак отклонения', rate: 'Ставка за период',
  periods: 'Количество периодов', currency: 'Валюта', price_basis: 'Уровень цен',
  baseline: 'Исходное', scenario: 'Проект', passport: 'Паспорт', method: 'Метод',
  violated: 'Нарушений', unknown: 'Проверок без данных', checked: 'Завершённых проверок',
  violation_ratio: 'Доля нарушений',
};

const terms: Record<string, string> = {
  min: 'Нижняя граница', max: 'Верхняя граница', range: 'Интервал', in: 'Допустимые значения',
  baseline_minus_scenario: 'Исходное минус проект', signed_difference: 'Изменение с учётом направления',
  weighted_mean: 'Взвешенное среднее', full_loss: 'Полная потеря достижимости',
  mandatory_violation: 'Любое обязательное нарушение', compliant: 'Выполнено', violated: 'Нарушено',
  unknown: 'Недостаточно данных', not_applicable: 'Неприменимо',
};

interface Props {
  result?: ScenarioResult;
  criteria: RiskGroup[];
  derived?: Indicator[];
  state: ScenarioState;
  onState: (state: ScenarioState) => void;
  layerId?: string;
  onLayer: (id: string) => void;
  onNavigate: () => void;
}

function display(value: unknown): string {
  if (typeof value === 'string') return terms[value] ?? value;
  if (typeof value === 'boolean') return value ? 'Да' : 'Нет';
  if (Array.isArray(value)) return value.map(display).join(' · ');
  if (value && typeof value === 'object') return Object.entries(value)
    .filter(([, entry]) => entry !== null && entry !== undefined)
    .map(([key, entry]) => labels[key] ? `${labels[key]} ${display(entry)}` : display(entry)).join(' · ');
  return number(value, 6);
}

function Comparison({item}: {item: RiskComponent}) {
  const baseline = item.baseline !== undefined ? item.baseline : item.baseline_value;
  const scenario = item.scenario !== undefined ? item.scenario : item.scenario_value;
  if (baseline === undefined && scenario === undefined && item.delta === undefined) return null;
  const change = item.change_pct;
  const items = scenarioStates.map(({value, label}) => {
    const raw = value === 'baseline' ? baseline : value === 'scenario' ? scenario : item.delta;
    const unit = typeof raw === 'number' && item.unit ? ` ${item.unit}` : '';
    const sign = value === 'delta' && typeof raw === 'number' && raw > 0 ? '+' : '';
    const amount = change === undefined ? display(raw) : number(raw, 2);
    return {key: String(value), label, children: `${sign}${amount}${unit}`};
  });
  if (change !== undefined) {
    const percent = change === null ? '—' : `${change > 0 ? '+' : ''}${criterionValue(change, 2)} %`;
    items.push({key: 'change_pct', label: 'Относительное изменение', children: percent});
  }
  return <Descriptions size="small" column={change === undefined ? {xs: 1, sm: 3} : 1} items={items} />;
}

function Details({item}: {item: RiskComponent}) {
  const entries = [
    ...Object.entries(item.normalization ?? {}).map(([key, value]) => [labels[key], value]),
    ['Агрегация', item.aggregation === 'max' ? 'Максимум' : item.aggregation], ['Редакция', item.version],
    ['Исходная проверка', item.baseline_check], ['Проектная проверка', item.scenario_check],
    ['Исходное отклонение до отсечения', item.baseline_raw_value], ['Проектное отклонение до отсечения', item.raw_value],
    ['Вклад в оценку', item.contribution], ['Номер показателя', item.indicator_numbers?.join(', ')],
    ['Нарушение', item.violation_change && {new:'Новое', persistent:'Сохранилось', resolved:'Устранено'}[item.violation_change]],
    ['Источник', item.source], ['Источники показателей', item.input_sources],
    ...Object.entries(item.cash_flows ?? {}).map(([key, value]) => [`Потоки · ${labels[key]}`, value]),
    ...Object.entries(item.counts ?? {}).map(([key, value]) => [`Проверки · ${labels[key]}`, value]),
  ].filter(([label, value]) => label && value !== undefined && value !== null);
  if (!entries.length) return null;
  return <Descriptions size="small" column={1} items={entries.map(([label, value]) => ({
    key: String(label), label: String(label), children: display(value),
  }))} />;
}

function PopulationAccess({comparison}: {comparison: NonNullable<RiskComponent['comparison']>}) {
  const baseline = comparison.population_baseline;
  const scenario = comparison.population_scenario;
  if (!baseline && !scenario) return null;
  const fields = [
    ['reachable_share', 'Доля достижимых целей', 'б.р.'],
    ['within_share', 'Доля целей в пределах норматива', 'б.р.'],
    ['minutes', 'Среднее время достижимых маршрутов', 'мин'],
  ] as const;
  return <Card size="small" title="Доступность по размещению населения" className="scenario-criterion-card">
    <Space orientation="vertical" className="full-width">
      {fields.map(([id, name, unit]) => {
        const before = baseline?.[id];
        const after = scenario?.[id];
        return <div key={id}>
          <Typography.Text strong>{name}</Typography.Text>
          <Comparison item={{id, name, unit, baseline: before, scenario: after,
            delta: before != null && after != null ? after - before : null}} />
        </div>;
      })}
      {baseline?.reason && <Typography.Text type="secondary">Исходное · {display(baseline.reason)}</Typography.Text>}
      {scenario?.reason && <Typography.Text type="secondary">Проект · {display(scenario.reason)}</Typography.Text>}
    </Space>
  </Card>;
}

export default function ScenarioCriteriaPanel({result, criteria, derived = [], state, onState, layerId, onLayer, onNavigate}: Props) {
  const [path, setPath] = useState<string[]>([]);
  const navigated: RiskComponent[] = [];
  let entries: RiskComponent[] = criteria;
  for (const id of path) {
    const item = entries.find(entry => entry.id === id);
    if (!item) break;
    navigated.push(item);
    entries = item.components ?? [];
  }
  const current = navigated.at(-1);
  const navigate = (next: string[]) => {setPath(next); onNavigate();};
  const layer = (item: RiskComponent) => result
    ? item.layer_id ?? result.layers.find(candidate => candidate.id === item.id)?.id
    : derived.find(row => row.criterion_id === item.id && row.map?.available)?.id;
  const layerButton = (item: RiskComponent) => {
    const id = layer(item);
    return <Button size="small" icon={<EyeOutlined />} disabled={!id} type={id && id === layerId ? 'primary' : 'default'}
      onClick={() => {if (id) onLayer(id);}}>Показать слой</Button>;
  };
  const formatScore = (item: RiskComponent) => item.value === null || item.value === undefined ? '—' : criterionValue(item.value);
  const profileState = state === 'baseline' ? 'baseline' : 'scenario';
  const profile = current?.operation === 'k_sd' && current.components?.length === 4 ? current.components : undefined;
  const group = (current ? navigated[0] : undefined) as RiskGroup | undefined;
  const legalLabel = (item: RiskComponent) => (item as RiskGroup).admissibility_label;

  return <Space orientation="vertical" size="middle" className="criteria-panel">
    {!result && <Typography.Text type="secondary">Оценки появятся после расчёта сценария.</Typography.Text>}
    {result && !current && <Space wrap>
      <Typography.Text strong>{result.name}</Typography.Text>
      {result.is_synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}
      <Button size="small" icon={<DownloadOutlined />} href={scenarioDownload(result.id)}>Скачать результат JSON</Button>
    </Space>}
    {result && <Segmented block aria-label="Состояние территории" options={scenarioStates} value={state} onChange={onState} />}
    {current && <>
      <div className="criteria-navigation">
        <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => navigate(path.slice(0, -1))}>Назад</Button>
        <Breadcrumb items={[
          {title: <Button type="link" size="small" onClick={() => navigate([])}>Критерии</Button>},
          ...navigated.map((item, index) => ({title: index === navigated.length - 1 ? item.name
            : <Button type="link" size="small" onClick={() => navigate(path.slice(0, index + 1))}>{item.name}</Button>})),
        ]} />
      </div>
      <Card size="small" title={current.name} className="scenario-criterion-card">
        <Space orientation="vertical" className="full-width">
          <Space wrap>
            <Typography.Text strong>{formatScore(current)}</Typography.Text>
            {group?.admissibility_label && current === group && <Tag color={group.admissibility === 'inadmissible' ? 'red' : undefined}>{group.admissibility_label}</Tag>}
            {current.weight != null && <Typography.Text type="secondary">Вес {weightValue(current.weight)}</Typography.Text>}
            {layerButton(current)}
          </Space>
          {current.reason && <Typography.Text type="secondary">{current.reason}</Typography.Text>}
          <Comparison item={current} />
          <Details item={current} />
        </Space>
      </Card>
      {profile && <SupportProfile name={current.name} dimensions={profile.map(item => ({
        value: typeof item[profileState] === 'number' ? item[profileState] : null, precision: 3,
      }))} stateLabel={scenarioStates.find(item => item.value === profileState)?.label} />}
      {current.comparison && <PopulationAccess comparison={current.comparison} />}
    </>}
    {current && derived.filter(item => item.criterion_id === current.id).map(item =>
      <Card key={item.id} size="small" title={item.name} className="scenario-criterion-card">
        <Space wrap>
          <Typography.Text strong>{indicatorValue(item)} {item.value !== null && item.unit}</Typography.Text>
          {item.value === null && item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
          <Button size="small" icon={<EyeOutlined />} disabled={!item.map?.available}
            type={item.id === layerId ? 'primary' : 'default'} onClick={() => onLayer(item.id)}>Показать слой</Button>
        </Space>
      </Card>)}
    {entries.map(item => <Card key={item.id} size="small" className="scenario-criterion-card"
      title={<Typography.Text strong className="criterion-title">{item.name}</Typography.Text>}>
      <Space orientation="vertical" className="full-width" size="small">
        <Space wrap>
          <Typography.Text strong>{item.change_pct !== undefined && 'Риск '}{formatScore(item)}
            {current && item.raw_value === undefined && item.change_pct === undefined && item.unit ? ` ${item.unit}` : ''}</Typography.Text>
          {item.weight != null && <Typography.Text type="secondary">Вес {weightValue(item.weight)}</Typography.Text>}
          {!result?.is_synthetic && item.is_synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}
          {legalLabel(item) && <Tag color={item.value === 1 ? 'red' : undefined}>{legalLabel(item)}</Tag>}
          {item.status !== 'disabled' && !current && state !== 'scenario' && <Typography.Text type="secondary">
            {scenarioStates.find(option => option.value === state)?.label} {display(state === 'baseline' ? item.baseline_value : item.delta)}
          </Typography.Text>}
        </Space>
        {!current && item.value != null && <Progress percent={item.value * 100} showInfo={false} size="small"
          status={item.value === 1 ? 'exception' : 'normal'}
          aria-label={`${item.name} ${formatScore(item)}`} />}
        {item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
        {current && <Comparison item={item} />}
        {item.value != null && item.status !== 'disabled' && (result || derived.some(row => row.criterion_id === item.id)) && <Space wrap>
          {layerButton(item)}
          <Button size="small" icon={<ArrowRightOutlined />} disabled={!!current && !item.components?.length && !item.normalization && !item.source}
            onClick={() => navigate([...path, item.id])}>Подробнее</Button>
        </Space>}
      </Space>
    </Card>)}
    {!entries.length && !current && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Нет оценок" />}
    {result && !current && <Collapse size="small" items={[{key: 'versions', label: 'Версии результата', children: <Descriptions size="small" column={1} items={[
      {key: 'assignment', label: 'Задание', children: result.assignment_id},
      {key: 'assignment-version', label: 'Версия задания', children: result.assignment_version},
      {key: 'baseline-version', label: 'Исходное состояние', children: result.baseline_version},
      {key: 'scenario-version', label: 'Сценарий', children: result.scenario_version},
      {key: 'method-version', label: 'Методика', children: result.method_version},
    ]} />}]} />}
  </Space>;
}
