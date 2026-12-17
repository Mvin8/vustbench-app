import { useState } from 'react';
import { Breadcrumb, Button, Card, Collapse, Descriptions, Empty, Progress, Space, Table, Tag, theme, Typography } from 'antd';
import { ArrowLeftOutlined, EyeOutlined } from '@ant-design/icons';
import { scenarioStates } from './api';
import type { RiskComponent, RiskGroup, ScenarioResult, ScenarioState } from './api';
import { criterionValue, syntheticInputsLabel, weightValue } from './metric';
import { number, percent } from './format';
import SupportProfile from './SupportProfile';

const labels: Record<string, string> = {
  type: 'Правило', threshold: 'Порог', scale: 'Шкала отклонения', horizon: 'Горизонт',
  limit: 'Предел', unit: 'Единица измерения', numerator: 'Числитель', denominator: 'Знаменатель',
  threshold_minutes: 'Норматив времени, мин', sign: 'Знак отклонения', rate: 'Ставка за период',
  periods: 'Количество периодов', currency: 'Валюта', price_basis: 'Уровень цен',
  baseline: 'Исходное', scenario: 'Проект', passport: 'Паспорт', method: 'Метод',
  violated: 'Нарушений', unknown: 'Проверок без данных', checked: 'Завершённых проверок',
  violation_ratio: 'Доля нарушений', project: 'В квартале', neighbors: 'У соседей',
};

const terms: Record<string, string> = {
  min: 'Нижняя граница', max: 'Верхняя граница', range: 'Интервал', in: 'Допустимые значения',
  baseline_minus_scenario: 'Исходное минус проект', signed_difference: 'Изменение с учётом направления',
  weighted_mean: 'Взвешенное среднее', full_loss: 'Полная потеря достижимости',
  mandatory_violation: 'Любое обязательное нарушение', compliant: 'Выполнено', violated: 'Нарушено',
  unknown: 'Недостаточно данных', not_applicable: 'Неприменимо',
};

interface Props {
  result: ScenarioResult;
  state: ScenarioState;
  layerId?: string;
  onLayer: (id?: string) => void;
  onNavigate: () => void;
}

function display(value: unknown): string {
  if (typeof value === 'string') return terms[value] ?? value;
  if (typeof value === 'boolean') return value ? 'Да' : 'Нет';
  if (Array.isArray(value)) return value.map(display).join(' · ');
  if (value && typeof value === 'object') return Object.entries(value)
    .filter(([, entry]) => entry !== null && entry !== undefined)
    .map(([key, entry]) => labels[key] ? `${labels[key]} ${display(entry)}` : display(entry)).join(' · ');
  return number(value, 3);
}

function Comparison({item}: {item: RiskComponent}) {
  const baseline = item.baseline !== undefined ? item.baseline : item.baseline_value;
  const scenario = item.scenario !== undefined ? item.scenario : item.scenario_value;
  if (baseline == null && scenario == null && item.delta == null) return null;
  const change = item.change_pct;
  const items = scenarioStates.map(({value, label}) => {
    const raw = value === 'baseline' ? baseline : value === 'scenario' ? scenario : item.delta;
    const unit = typeof raw === 'number' && item.unit && item.unit!=='б.р.' ? ` ${item.unit}` : '';
    const sign = value === 'delta' && typeof raw === 'number' && raw > 0 ? '+' : '';
    const amount = item.operation==='k_sd' ? number(raw,4) : change === undefined ? display(raw) : number(raw, 2);
    return {key: String(value), label, children: `${sign}${amount}${unit}`};
  });
  if (change !== undefined) {
    const percent = change === null ? '—' : `${change > 0 ? '+' : ''}${criterionValue(change, 2)} %`;
    items.push({key: 'change_pct', label: 'Относительное изменение', children: percent});
  }
  return <Descriptions size="small" column={change === undefined ? {xs: 1, sm: 3} : 1} items={items} />;
}

function Details({item, result}: {item: RiskComponent; result?: ScenarioResult}) {
  const service = item.service ?? (item.indicator?.startsWith('provision:') ? item.indicator.slice(10) : undefined);
  const norm = service && result?.service_norms?.[service];
  const indicator = result?.indicators.find(row => row.id === item.indicator);
  const entries = [
    ...Object.entries(item.normalization ?? {}).map(([key, value]) => [labels[key], value]),
    ['Показатель', indicator?.name],
    ['Норматив времени, мин', norm && norm.threshold_minutes],
    ['Спрос на 1 000 жителей', norm && norm.demand_per_1000],
    ...(['baseline','scenario'] as const).map(state => {
      const row = service && result?.service_totals?.[state][service];
      return [labels[state] + ' · Удовлетворённый спрос', row ? display(row.supplied)+' из '+display(row.demand) : undefined];
    }),
    ['Цель достигнута', item.achieved], ['Ущерб', item.damage_parts],
    ['Тип территории', item.settlement?.baseline || item.settlement?.scenario ? item.settlement : undefined],
    ['Исходная проверка', item.baseline_check], ['Проектная проверка', item.scenario_check],
    ['Вклад в оценку', item.contribution], ['Номер показателя', item.indicator_numbers?.length ? item.indicator_numbers.join(', ') : undefined],
    ['Нарушение', item.violation_change && {new:'Новое', persistent:'Сохранилось', resolved:'Устранено'}[item.violation_change]],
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

const thresholdNames: Record<string,string> = {
  goals: 'Отклонение от целей', damage: 'Ожидаемый ущерб', support: 'Минимальная поддержка', investment: 'Привлекательность',
};
const checks: Record<string,string> = {
  passed: 'Не сработало', triggered: 'Сработало', unknown: 'Нет данных', not_applicable: 'Неприменимо',
};
const financialNames: Record<string,string> = {
  capex: 'Капитальные затраты', opex: 'Эксплуатационные затраты', revenue: 'Выручка',
  npv: 'Чистый дисконтированный доход', irr: 'Внутренняя норма доходности',
  pi: 'Индекс рентабельности', pp: 'Срок окупаемости', roi: 'Рентабельность инвестиций', arr: 'Учётная доходность',
};

function ScoreBar({value, label, efficiency=false, compact=false}: {
  value?: number | null; label:string; efficiency?:boolean; compact?:boolean;
}) {
  const {token} = theme.useToken();
  const risk = value == null ? null : efficiency ? 1 - value : value;
  const color = risk == null ? token.colorFillSecondary : risk < 0.5
    ? `color-mix(in srgb, ${token.colorSuccess}, ${token.colorWarning} ${risk*200}%)`
    : `color-mix(in srgb, ${token.colorWarning}, ${token.colorError} ${(risk-0.5)*200}%)`;
  return <div>
    {!compact && <Typography.Text type="secondary">{label}</Typography.Text>}
    <div className="score-scale">
      <Typography.Text type="secondary">0</Typography.Text>
      {value == null ? <div className="score-track" style={{background:color}} /> :
        <div className="score-track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={1}
          aria-valuenow={value} aria-valuetext={criterionValue(value)}>
          <Progress aria-hidden percent={value*100} showInfo={false} strokeColor={color} status="normal" />
          <span className="score-marker" style={{left:`${value*100}%`, background:color, borderColor:token.colorBgContainer}} />
        </div>}
      <Typography.Text type="secondary">1</Typography.Text>
      <Typography.Text strong style={{fontSize:token.fontSizeLG}}>{value == null ? '—' : criterionValue(value)}</Typography.Text>
    </div>
  </div>;
}

function pendingGoals(item:RiskComponent) {
  return item.id === 'goals' && item.value == null && !item.components?.length;
}

function riskScore(item:RiskGroup) {
  return item.value ?? item.observed_loss?.maximum ?? item.parks?.project_share ?? item.parks?.share ??
    item.walk_access?.loss ?? (item.id === 'investment' ? item.components.find(part=>part.id==='project')?.value : null);
}

function riskTag(item:RiskGroup) {
  if (item.value == null) return riskScore(item) == null ? <Tag>Нет оценки</Tag> : <Tag color="gold">Частичная оценка</Tag>;
  if (item.id === 'legal' && item.components.some(rule=>rule.id==='park-preservation-1')) return <Tag color="gold">Тестовое условие</Tag>;
}

function RiskSummary({item, result}: {item:RiskGroup; result:ScenarioResult}) {
  const score = riskScore(item);
  const parks = item.parks;
  const walk = item.walk_access;
  const parkRule = item.components.find(rule=>rule.id==='park-preservation-1');
  const total = item.components.find(part=>part.id==='total');
  const project = item.components.find(part=>part.id==='project');
  const area = result.passport.block_ids.length === 1 ? 'квартала' : 'выбранных кварталов';
  if (item.id === 'social') {
    const groups = item.components.filter(g=>g.value != null);
    const worst = score && score>0 ? groups.find(g=>g.value===score) : undefined;
    const declines = worst?.components?.filter(c=>typeof c.delta==='number' && c.delta<0) ?? [];
    const services = declines.flatMap(axis=>axis.components ?? [])
      .filter(part=>typeof part.delta==='number' && part.delta<0)
      .flatMap(part=>part.components ?? [])
      .filter(service=>typeof service.delta==='number' && service.delta<0);
    return <>
      {worst ? <div>Сильнее всего снизилась поддержка группы <strong>«{worst.name}»</strong>.
        {declines.length===1 && services.length===1 && services[0] ? <> По направлению «{declines[0]?.name}» снизился показатель
          «{services[0].name}» с {display(services[0].baseline)} до {display(services[0].scenario)}.</>
          : declines.length>0 && <> Показатели снизились по {declines.length===1 ? 'направлению' : 'направлениям'} {declines.map(c=>'«'+c.name+'»').join(', ')}.</>}</div>
        : groups.length ? <div>У всех групп с данными поддержка сохранилась или выросла.</div>
        : <div>Для сравнения нужны данные по четырём направлениям поддержки до и после проекта.</div>}
      {groups.length>0 && <Typography.Text type="secondary">Риск равен наибольшему снижению поддержки.
        {groups.length<item.components.length && <> В расчёт вошли {groups.length} из {item.components.length} групп.</>}
      </Typography.Text>}
    </>;
  }
  if (parks && item.value == null) {
    const share = parks.project_share ?? parks.share;
    const scope = parks.project_share != null ? area : 'зоны с соседними кварталами';
    return <>
      <div>{parks.new_m2 > 0 ? <>Здания займут <strong>{number(parks.new_m2,2)} м²</strong> ранее свободной земли в парках.
        Это {criterionValue(share*100,2)} % площади {scope}.</> : 'Здания не займут новых участков в парках.'}</div>
      <Typography.Text type="secondary">В расчёт вошли только парки. Общий ущерб природе пока неизвестен.</Typography.Text>
    </>;
  }
  if (walk && item.value == null) return <>
    <div>Доля пеших маршрутов в пределах норматива {walk.baseline===walk.scenario
      ? <>осталась прежней ({percent(walk.scenario)}).</>
      : <>{walk.loss>0 ? 'снизилась' : 'выросла'} с {percent(walk.baseline)} до {percent(walk.scenario)}.</>}
      {!walk.loss && ' Риск возникает только при снижении этой доли.'}</div>
    <Typography.Text type="secondary">Сравнили время ходьбы от тех же домов до сервисов, которые сменили адрес.
      Вместимость и поездки на транспорте не учитывали.</Typography.Text>
  </>;
  if (parkRule && item.components.length===1) {
    const rows = parkRule.components?.filter(c=>c.scenario_check!=='not_applicable') ?? [];
    const count = rows.filter(c=>c.scenario_check==='violated').length;
    const buildings = new Map(result.building_layers?.scenario.features.map(({properties:p})=>[p.id,p.name]));
    return <>
      <div>{count>0 ? <>На свободные участки парков заходят <strong>{count} из {rows.length}</strong> зданий.
        По условиям теста даже одно нарушение даёт максимальный риск.</>
          : item.value===0 ? 'Ни одно здание не занимает свободные участки парков.' : 'Для проверки нужны границы парков и зданий.'}</div>
      <Typography.Text type="secondary">Тест проверяет только сохранность парков. Он не определяет законность проекта.</Typography.Text>
      {!!rows.length && <Collapse size="small" ghost items={[{key:'checks',label:'Проверка по зданиям',children:
        <Table size="small" pagination={false} rowKey="id" dataSource={rows} columns={[
          {title:'Здание',render:(_,row)=>String(buildings.get(row.id) || row.name)},
          {title:'Занято в парке, м²',align:'right',render:(_,row)=>number(row.scenario,2)},
          {title:'Условие',render:(_,row)=>display(row.scenario_check)},
        ]} />
      }]} />}
    </>;
  }
  if (item.id==='legal' && !item.components.length) return <>
    {!!result.building_layers?.services?.features.length && <div>Все сервисы проекта разрешены в своих зонах.</div>}
    <div>В задании нет обязательных правил застройки. Без них правовой риск оценить нельзя.</div>
  </>;
  if (item.id==='investment' && total) {
    const change = (item.value == null ? project : total)?.change_pct;
    const coverage = total.coverage;
    return <>
      {change != null && <div>По прогнозу, стоимость земли {item.value==null ? 'в границах проекта' : 'во всей зоне влияния'}{' '}
        {change===0 ? 'не изменится' : <>{change<0 ? 'снизится' : 'вырастет'} на <strong>{criterionValue(Math.abs(change),2)} %</strong></>}.
        {change>=0 ? ' Потерь стоимости нет.' : ' Риск равен доле потери стоимости.'}</div>}
      {coverage && coverage.comparable<coverage.total
        ? <Typography.Text type="secondary">Для оценки всей зоны не хватает прогнозов. Есть данные по {coverage.comparable} из {coverage.total} кварталов.</Typography.Text>
        : item.value==null && <div>{total.reason}</div>}
    </>;
  }
  return <>
    {item.admissibility_label && <Tag color={item.admissibility==='inadmissible' ? 'red' : undefined}>{item.admissibility_label}</Tag>}
    {item.reason && <div>{item.reason}</div>}
  </>;
}

function Efficiency({result, expanded, navigate}: {
  result?: ScenarioResult; expanded: boolean; navigate: (next:string[]) => void;
}) {
  const item = result?.management_efficiency;
  const title = item?.name ?? 'Оценка эффективности управления развитием территории';
  const score = item?.value;
  const checksWithLimits = item?.checks.filter(check=>check.limit!=null) ?? [];
  const parts = item?.components.filter(part=>part.value!=null || part.weight!=null ||
    (part.id==='changes' && item.changes.components?.length) ||
    (part.id==='time' && (item.calendar.periods?.length || item.calendar.deadlines?.length)) ||
    (part.id==='goals' && item.target_objects.length)) ?? [];
  return <Space orientation="vertical" className="full-width">
    {expanded && <div className="criteria-navigation">
      <Button type="text" icon={<ArrowLeftOutlined />} onClick={()=>navigate([])}>Назад</Button>
      <Breadcrumb items={[{title:<Button type="link" size="small" onClick={()=>navigate([])}>Критерии</Button>},{title}]} />
    </div>}
    <Card size="small" className="scenario-criterion-card">
      <div className="score-heading">
        <Typography.Text strong>{title}</Typography.Text>
        {!expanded && item && <Button size="small" type="link" onClick={()=>navigate(['efficiency'])}>Подробнее</Button>}
      </div>
      {score!=null ? <ScoreBar value={score} efficiency label="Чем выше, тем лучше" /> :
        expanded ? <div>{!parts.length && !checksWithLimits.length
          ? 'Для итоговой оценки нужны значения критериев, их веса и пороги. Частичных оценок недостаточно.'
          : item?.reason || 'Не хватает данных для расчёта.'}</div> : <Tag>Нет оценки</Tag>}
      {expanded && item?.score!=null && <div>Исходный балл {display(item.score)}. Эффективность равна единице минус этот балл.</div>}
      {expanded && item?.forced && <Tag color="red">Достигнут предельный порог</Tag>}
    </Card>
    {expanded && item && <>
      {parts.map(part => {
        const path = part.criterion_path ?? (['land_take','damage'].includes(part.id) ? ['environment',part.id] : [part.id]);
        const related = result?.criteria.find(g=>g.id===path[0]);
        return <Card key={part.id} title={part.name} size="small" className="scenario-criterion-card">
          <Space orientation="vertical" className="full-width">
            <Space wrap><Typography.Text strong>{display(part.value)}</Typography.Text>
              {part.weight!=null && <span>Вес {display(part.weight)}</span>}
              {part.contribution!=null && <span>Вклад {display(part.contribution)}</span>}</Space>
            {part.reason && <Typography.Text type="secondary">{part.reason}</Typography.Text>}
            {part.id==='changes' && item.changes.components?.map(area=><div key={area.id}>
              {area.name} · {display(area.changed_m2)} из {display(area.available_m2)} м² · Вес {display(area.weight)}
            </div>)}
            {part.id==='time' && item.calendar.periods?.map(p=><div key={p.period}>
              Период {p.period} · {p.events.join(', ')} {p.objects?.join(', ')} · Эффект {display(p.effect)} · Накоплено {display(p.cumulative)}
            </div>)}
            {part.id==='time' && item.calendar.deadlines?.map(d=><div key={d.id}>
              {d.name} · Срок {d.deadline} · {d.first_reached ? 'Достигнута в периоде '+d.first_reached :
                d.achieved===false ? 'Не достигнута' : 'Нет полного ряда'}
            </div>)}
            {part.id==='goals' && item.target_objects.map(t=><div key={t.id}>
              {t.id} · {!t.present ? 'Отсутствует' : t.differences.length ? 'Расхождения в полях '+t.differences.join(', ') : 'Подтверждён'}
            </div>)}
            {related && !pendingGoals(related) && <Button size="small" onClick={()=>navigate(['efficiency', ...path])}>Подробнее</Button>}
          </Space>
        </Card>;
      })}
      {!!checksWithLimits.length && <Card size="small" title="Предельные условия">
        <Space orientation="vertical">{checksWithLimits.map(c=><div key={c.id}>
          <div>{thresholdNames[c.id]}</div>
          {display(c.actual)} {c.sign} {display(c.limit)} {c.unit} · {checks[c.status]}
          {c.id==='investment' && item.finance.metric && <div>{financialNames[item.finance.metric]}</div>}
        </div>)}</Space>
      </Card>}
    </>}
  </Space>;
}

export default function ScenarioCriteriaPanel({result, state, layerId, onLayer, onNavigate}: Props) {
  const [path, setPath] = useState<string[]>([]);
  const navigated: RiskComponent[] = [];
  let entries: RiskComponent[] = result.criteria;
  const fromSummary = path[0]==='efficiency';
  for (const id of fromSummary ? path.slice(1) : path) {
    const item = entries.find(entry => entry.id === id);
    if (!item) break;
    navigated.push(item);
    entries = item.components ?? [];
  }
  const current = navigated.at(-1);
  const navigate = (next: string[]) => {setPath(next); onNavigate();};
  const layerButton = (item: RiskComponent) => {
    if (item.id === 'investment' || navigated[0]?.id === 'investment') return null;
    const id = result.layers.find(candidate => candidate.id === (item.layer_id ?? item.id))?.id;
    if (!id) return null;
    const active = id === layerId;
    return <Button size="small" icon={<EyeOutlined />} type={active ? 'primary' : 'default'}
      onClick={() => onLayer(active ? undefined : id)}>{active ? 'Скрыть слой' : 'Показать слой'}</Button>;
  };
  const formatScore = (item: RiskComponent) => item.value === null || item.value === undefined ? '—' : criterionValue(item.value);
  const profile = current?.operation === 'k_sd' && current.components?.length === 4 ? current.components : undefined;
  const group = (current ? navigated[0] : undefined) as RiskGroup | undefined;
  const titleOf = (item: RiskComponent) => item.id === 'goals' ? 'Риск несоответствия целям развития' : item.name;

  const finance = result.management_efficiency?.finance;
  const finances = Object.entries(finance?.values ?? {}).filter(([,value])=>value!=null);
  const isSocial = group?.id==='social';
  const unavailable = isSocial ? entries.filter(row=>row.value==null) : [];
  const visible = entries.filter(row=>{
    if (isSocial) return row.value!=null;
    if (current?.id==='investment' && row.coverage && row.coverage.comparable < row.coverage.total) return false;
    if (current===group && group?.parks && group.value==null) return false;
    if (current?.id==='legal' && entries.length===1 && row.id==='park-preservation-1') return false;
    return true;
  });
  const more = (item:RiskComponent) => <Button size="small" type="link"
    onClick={()=>navigate([...path,item.id])}>Подробнее</Button>;
  const socialTable = (rows:RiskComponent[]) => <Table size="small" rowKey="id" pagination={false}
    dataSource={rows} scroll={{x:510}} columns={[
      {title:group===current ? 'Поддержка группы' : 'Показатель', render:(_,row)=><div>
        {row.name}{row.weight!=null && <div><Typography.Text type="secondary">Вес {weightValue(row.weight)}</Typography.Text></div>}
        {!result.is_synthetic && row.is_synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}
      </div>},
      {title:'Исходное',align:'right',render:(_,row)=>number(row.baseline,4)},
      {title:'Проект',align:'right',render:(_,row)=>number(row.scenario,4)},
      {title:group===current ? 'Риск' : 'Изменение',align:'right',render:(_,row)=>group===current
        ? formatScore(row) : display(row.delta)},
      {title:'',render:(_,row)=>row.status!=='disabled' && (row.components?.length || row.service || row.layer_id)
        ? more(row) : null},
    ]} />;

  if (fromSummary && !current) return <Efficiency result={result} expanded navigate={navigate} />;
  return <Space orientation="vertical" size="small" className="criteria-panel">
    {!current && <Typography.Text strong>Критерии</Typography.Text>}
    {current && <>
      <div className="criteria-navigation">
        <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => navigate(path.slice(0, -1))}>Назад</Button>
        <Breadcrumb items={[
          {title: <Button type="link" size="small" onClick={() => navigate([])}>Критерии</Button>},
          ...(fromSummary ? [{title:<Button type="link" size="small" onClick={()=>navigate(['efficiency'])}>Эффективность</Button>}] : []),
          ...navigated.slice(0,-1).map((item, index) => ({title:
            <Button type="link" size="small" onClick={() => navigate(path.slice(0, index + (fromSummary ? 2 : 1)))}>{titleOf(item)}</Button>})),
          {title:titleOf(current)},
        ]} />
      </div>
      <Card size="small" className="scenario-criterion-card">
        <Space orientation="vertical" className="full-width">
          {group && current === group ? <>
            <Space wrap><Typography.Text strong>{titleOf(group)}</Typography.Text>{riskTag(group)}{layerButton(current)}</Space>
            <RiskSummary item={group} result={result} />
            {riskScore(group)!=null && <ScoreBar value={riskScore(group)} label={titleOf(group)} compact />}
          </> : <>
            <Space wrap>
              <Typography.Text strong>{titleOf(current)}</Typography.Text>
              {current.operation==='k_sd' && current.value!=null && <span>Риск {formatScore(current)}</span>}
              {current.weight != null && <Typography.Text type="secondary">Вес {weightValue(current.weight)}</Typography.Text>}
              {layerButton(current)}
            </Space>
            {current.reason && <Typography.Text type="secondary">{current.reason}</Typography.Text>}
            <Comparison item={current} />
            {current.operation!=='k_sd' && <Details item={current} result={result} />}
          </>}
        </Space>
      </Card>
      {profile && <div className="profile-pair">{(['baseline', 'scenario'] as const).map(profileState =>
        <SupportProfile key={profileState} name={current.name} dimensions={profile.map(item => ({
          value: typeof item[profileState] === 'number' ? item[profileState] : null, precision: 3,
        }))} stateLabel={scenarioStates.find(item => item.value === profileState)?.label} />)}</div>}
      {current.id==='investment' && finance && finances.length>0 && <Card size="small" title="Показатели инвестора">
        <Space orientation="vertical">{finances.map(([id, value])=>{
          const percent=['irr','roi','arr'].includes(id);
          const unit=percent ? '%' : id==='pp' ? 'пер.' : id==='pi' ? '' : finance.currency;
          return <div key={id}>{financialNames[id]} · {display(percent ? value!*100 : value)} {unit}</div>;
        })}</Space>
      </Card>}
      {current.comparison && <PopulationAccess comparison={current.comparison} />}
    </>}
    {isSocial && !!visible.length && socialTable(visible)}
    {!!unavailable.length && <Collapse size="small" ghost items={[{key:'missing',
      label:'Недостаточно данных ('+unavailable.length+')', children:socialTable(unavailable)}]} />}
    {!isSocial && visible.map(item => <Card key={item.id} size="small" className="scenario-criterion-card">
      <div className="score-heading">
        <Space wrap size="small">
          <Typography.Text strong>{titleOf(item)}</Typography.Text>
          {!current && (pendingGoals(item) ? <Tag color="blue">В разработке</Tag> : riskTag(item as RiskGroup))}
          {!result.is_synthetic && item.is_synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}
        </Space>
        {item.status!=='disabled' && !pendingGoals(item) && <Space wrap size="small">
          {layerButton(item)}
          {(!current || !!item.components?.length || (!!item.normalization && item.change_pct===undefined)) && more(item)}
        </Space>}
      </div>
      {!current ? <>
        {riskScore(item as RiskGroup)!=null && <ScoreBar value={riskScore(item as RiskGroup)} label={titleOf(item)} compact />}
        {item.value != null && state !== 'scenario' && <Typography.Text type="secondary">
          {scenarioStates.find(option => option.value === state)?.label} {display(state === 'baseline' ? item.baseline_value : item.delta)}
        </Typography.Text>}
      </> : <>
        <Space wrap>
          {item.change_pct===undefined && <Typography.Text strong>{formatScore(item)}
            {item.raw_value === undefined && item.unit ? ' '+item.unit : ''}</Typography.Text>}
          {item.weight != null && <Typography.Text type="secondary">Вес {weightValue(item.weight)}</Typography.Text>}
        </Space>
        {item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
        <Comparison item={item} />
      </>}
    </Card>)}
    {!current && <Efficiency result={result} expanded={false} navigate={navigate} />}
    {!entries.length && !current && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Нет оценок" />}
  </Space>;
}
