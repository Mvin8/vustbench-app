import { useState, type ReactNode } from 'react';
import { Breadcrumb, Button, Card, Collapse, Flex, Select, Tabs, Descriptions, Empty, Progress, Space, Table, Tag, theme, Typography } from 'antd';
import { ArrowLeftOutlined, EnvironmentOutlined, FundOutlined, EyeOutlined, LeftOutlined, RightOutlined, TeamOutlined } from '@ant-design/icons';
import { projectVersion, scenarioStates } from './api';
import type { BlockDetail, ProfileNode, ProfilePair, RiskComponent, RiskGroup, ScenarioResult, SupportSummary } from './api';
import { criterionValue, effectValue, efficiencyTitle, hasSignedEffects, hasDetails, pilotLabel, scorePoints, supportDelta } from './metric';
import { criterionFacts, millions, number, percent } from './format';
import { comparisonPrecision, hasExternalEffect, supportRows, type SupportRow } from './indicatorCatalog';
import SupportProfile from './SupportProfile';

const labels: Record<string, string> = {
  baseline: 'Исходное', scenario: 'Проект',
  violated: 'Нарушений', unknown: 'Проверок без данных', checked: 'Завершённых проверок',
  applicable: 'Применимых проверок', violation_ratio: 'Доля нарушений', project: 'В квартале', neighbors: 'У соседей',
};

const terms: Record<string, string> = {
  compliant: 'Выполнено', violated: 'Нарушено',
  unknown: 'Недостаточно данных', not_applicable: 'Неприменимо',
};

interface Props {
  result: ScenarioResult;
  layerId?: string;
  onLayer: (id?: string) => void;
  onNavigate: () => void;
}

function display(value: unknown): string {
  if (typeof value === 'string') return terms[value] ?? value;
  if (typeof value === 'boolean') return value ? 'Да' : 'Нет';
  if (Array.isArray(value)) return value.map(display).join(' · ');
  if (value && typeof value === 'object') return Object.entries(value)
    .filter(([key, entry]) => labels[key] && entry != null)
    .map(([key, entry]) => `${labels[key]} ${display(entry)}`).join(' · ');
  return number(value, 3);
}

function localRatio(value?:number|null, counts?:{supplied:number;demand:number}) {
  return <>{number(value,4)}{counts && <div>{counts.supplied} из {counts.demand}</div>}</>;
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
    const digits = comparisonPrecision(item.delta, item.operation==='k_sd' ? 4 : change === undefined ? 3 : 2);
    const amount = typeof raw==='number' ? number(raw,digits) : display(raw);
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
  const estimatedAccess = norm && norm.demand_per_1000===null;
  const indicator = result?.indicators.find(row => row.id === item.indicator || item.indicator_ids?.includes(row.id));
  const entries = [
    ['Доступная площадь, м²', item.available_m2], ['Изменённая площадь, м²', item.changed_m2],
    ['Показатель', indicator?.visible ? undefined : indicator?.name],
    ['Вместимость', service && item.is_estimated && !estimatedAccess ? 'Есть восстановленные значения' : undefined],
    ['Потеря доступности', item.loss], ['Относительная задержка', item.delay],
    ...(['baseline','scenario'] as const).map(state => {
      const row = service && result?.service_totals?.[state][service];
      return [labels[state] + (estimatedAccess ? ' · Жители в пределах порога' : ' · Удовлетворённый спрос'), row ? display(row.supplied)+' из '+display(row.demand) : undefined];
    }),
    ['Цель достигнута', item.achieved], ['Ущерб', item.damage_parts],
    ['Тип территории', item.settlement?.baseline || item.settlement?.scenario ? item.settlement : undefined],
    ['Исходная проверка', item.baseline_check], ['Проектная проверка', item.scenario_check],
    ['Вклад, баллы', item.contribution==null ? undefined : scorePoints(item.contribution,true)], ['Номер показателя', item.indicator_numbers?.length ? item.indicator_numbers.join(', ') : undefined],
    ['Нарушение', item.violation_change && {new:'Новое', persistent:'Сохранилось', resolved:'Устранено'}[item.violation_change]],
    ...Object.entries(item.counts ?? {}).filter(([key])=>labels[key]).map(([key, value]) => [`Проверки · ${labels[key]}`, value]),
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
    ['within_share', 'Доля целей в пределах порога', 'б.р.'],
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
  damage: 'Ожидаемый ущерб', support: 'Минимальная поддержка',
};
const checks: Record<string,string> = {
  passed: 'Не сработало', triggered: 'Сработало', unknown: 'Нет данных', not_applicable: 'Неприменимо',
};
function ScoreBar({value, label, efficiency=false, showValue=true, risk=false, signed=false}: {
  value?: number | null; label:string; efficiency?:boolean; showValue?:boolean; risk?:boolean; signed?:boolean;
}) {
  const {token} = theme.useToken();
  if (value==null) return <Typography.Text type="secondary">—</Typography.Text>;
  if (signed) return <div role="meter" aria-label={label} aria-valuemin={-1} aria-valuemax={1}
    aria-valuenow={value} aria-valuetext={effectValue(value)}
    style={{display:'grid',gridTemplateColumns:'1fr 1px 1fr',alignItems:'center'}}>
    <Progress aria-hidden showInfo={false} percent={Math.max(0,-value)*100} strokeColor={token.colorError}
      style={{transform:'scaleX(-1)'}}/>
    <span style={{height:14,background:token.colorTextSecondary}}/>
    <Progress aria-hidden showInfo={false} percent={Math.max(0,value)*100} strokeColor={token.colorSuccess}/>
  </div>;
  return <div className="score-scale">
    <Progress aria-label={label} aria-valuetext={criterionValue(value)} percent={value*100} showInfo={false} status="normal"
      strokeColor={efficiency ? token.colorSuccess : risk
        ? 'linear-gradient(to right, #ffe5e0, #ffb5a9 35%, #ed7775 65%, #963e51)'
        : token.colorPrimary}
      styles={risk ? {rail:{containerType:'inline-size'},track:{backgroundSize:'100cqi 100%'}} : undefined}
      size={efficiency || risk ? 'default' : 'small'} />
    {!efficiency && showValue && <Typography.Text strong>{scorePoints(value)}</Typography.Text>}
  </div>;
}

function pendingGoals(item:RiskComponent) {
  return item.id === 'goals' && item.value == null && !item.components?.length;
}

function riskScore(item:RiskGroup) {
  if (item.methodology_version===projectVersion) return item.value;
  return item.value ?? item.observed_loss?.maximum ?? item.parks?.project_share ?? item.parks?.share ??
    item.walk_access?.loss ?? (item.id === 'investment' ? item.components.find(part=>part.id==='project')?.value : null);
}

function riskTag(item:RiskGroup) {
  if (item.damage_estimate) return <Tag color="gold">{pilotLabel}</Tag>;
  if (item.value == null) return riskScore(item) == null ? <Tag>Нет оценки</Tag> : <Tag color="gold">Частичная оценка</Tag>;
  if (item.id === 'legal' && item.components.some(rule=>rule.id==='park-preservation-1')) return <Tag color="gold">Тестовое условие</Tag>;
  if (item.is_estimated && item.aggregation==='capitalization_loss') return <Tag color="gold">Прогноз стоимости земли</Tag>;
}

function GroupDetails({item, result}: {item:RiskGroup; result:ScenarioResult}) {
  const facts = criterionFacts(item);
  const walk = item.walk_access;
  const parkRule = !result.management_efficiency && item.id==='legal' && item.components.length===1
    ? item.components.find(rule=>rule.id==='park-preservation-1') : undefined;
  const rows = parkRule?.components?.filter(c=>c.scenario_check!=='not_applicable') ?? [];
  const buildings = rows.length ? new Map(result.building_layers?.scenario.features.map(({properties:p})=>[p.id,p.name])) : null;
  return <>
    {item.admissibility_label && <Tag color={item.admissibility==='inadmissible' ? 'red' : undefined}>{item.admissibility_label}</Tag>}
    {item.value==null && item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
    {facts.length>0 && <Descriptions size="small" column={1} items={facts} />}
    {walk && item.value==null && <Descriptions size="small" column={1} items={[
      {key:'walk',label:'Пешие маршруты в пределах норматива',children:percent(walk.baseline)+' → '+percent(walk.scenario)},
    ]} />}
    {buildings && <Collapse size="small" ghost items={[{key:'checks',label:'Проверка по зданиям',children:
      <Table size="small" pagination={false} rowKey="id" dataSource={rows} columns={[
        {title:'Здание',render:(_,row)=>String(buildings.get(row.id) || row.name)},
        {title:'Занято в парке, м²',align:'right',render:(_,row)=>number(row.scenario,2)},
        {title:'Условие',render:(_,row)=>display(row.scenario_check)},
      ]} />
    }]} />}
  </>;
}

function SupportComparison({summary, groups}: {summary:SupportSummary; groups:RiskComponent[]}) {
  const {baseline:b, scenario:s, selected_count:total, loss, loss_groups} = summary;
  const names = (ids:string[]) => ids.map(id=>groups.find(g=>g.id===id)?.name ?? id).join(', ');
  const bounds = (label:string, state:SupportSummary['baseline']) => <div>
    <strong>{label} · {state.count} из {total}</strong>{' '}
    {state.reason ?? (state.gap===0 ? <>Одинаковая поддержка · {names(state.min_groups)}</> :
      <>Минимум · {names(state.min_groups)}<br/>Максимум · {names(state.max_groups)}</>)}
  </div>;
  return <Space orientation="vertical" size="small" className="full-width">
    <Table size="small" pagination={false} rowKey="name" dataSource={[
      {name:'Уровень поддержки', before:b.mean, after:s.mean, delta:summary.mean_delta},
      {name:'Разрыв между группами', before:b.gap, after:s.gap, delta:summary.gap_delta},
    ]} columns={[
      {title:'Оценка',dataIndex:'name'},
      {title:'До',align:'right',render:(_,r)=>number(r.before,4)},
      {title:'После',align:'right',render:(_,r)=>number(r.after,4)},
      {title:'Изменение',align:'right',render:(_,r)=>number(r.delta,4)},
    ]}/>
    <div><strong>Риск ухудшения · {number(loss,4)}</strong>
      {!!loss_groups.length && <div>Наибольшее снижение · {names(loss_groups)}</div>}
      {summary.reason && <div>{summary.reason}</div>}
    </div>
    {bounds('До',b)}
    {bounds('После',s)}
  </Space>;
}

function SocialDimensions({rows}: {rows:RiskComponent[]}) {
  const data = rows.map(({components,...row})=>components?.length ? {...row,components} : row);
  return <Table<RiskComponent> size="small" rowKey="id" pagination={false} scroll={{x:510}}
    dataSource={data} expandable={{childrenColumnName:'components',expandRowByClick:true}}
    columns={[
      {title:'Направление и показатели', render:(_,row)=><>
        {row.name}
        {(row.baseline!=null || row.scenario!=null) && <div>
          {number(row.baseline,comparisonPrecision(row.delta,4))} → {number(row.scenario,comparisonPrecision(row.delta,4))}
          {row.unit && row.unit!=='б.р.' && ' '+row.unit}
          {typeof row.delta==='number' && <> ({row.delta>0 ? '+' : ''}{criterionValue(row.delta,4)})</>}
        </div>}
        {row.value==null && row.reason && <div><Typography.Text type="secondary">{row.reason}</Typography.Text></div>}
      </>},
      {title:'Риск', align:'right', render:(_,row)=>scorePoints(row.value)},
      {title:'Вес', align:'right', render:(_,row)=>percent(row.weight)},
      {title:'Вклад, баллы', align:'right', render:(_,row)=>scorePoints(row.contribution,true)},
    ]} />;
}

function Efficiency({item, groups, navigate, layerButton}: {
  item: NonNullable<ScenarioResult['management_efficiency']>;
  groups: RiskGroup[];
  navigate: (next:string[]) => void;
  layerButton: (group:RiskGroup, compact:boolean)=>React.ReactNode;
}) {
  const limits = item.checks.filter(row=>row.limit!=null);
  const equalWeight = item.components[0]?.weight;
  const uniform = equalWeight!=null && item.components.every(row=>row.weight===equalWeight);
  const denied = item.admissibility==='inadmissible';
  const allowed = item.admissibility==='admissible';
  return <Card size="small" className="efficiency">
    <Space orientation="vertical" size="middle" className="full-width">
      <div>
        <Typography.Title level={5}>{item.name}</Typography.Title>
        <div className="score-heading">
          <Space align="baseline">
            <Typography.Title level={1} style={{margin:0}}>{scorePoints(item.value)}</Typography.Title>
            <Typography.Text type="secondary">из 100</Typography.Text>
          </Space>
          {item.admissibility_label && <Tag color={denied ? 'red' : allowed ? 'green' : undefined}>
            {denied ? 'Не прошёл проверку задания' : allowed ? 'Прошёл проверку задания' : item.admissibility_label}
          </Tag>}
        </div>
        {item.value!=null && <ScoreBar value={item.value} efficiency label={item.name} />}
        {item.forced && <Tag color="red">Достигнут предельный порог</Tag>}
        {item.value==null && <div>Рассчитано критериев {item.components.filter(part=>part.value!=null).length} из {item.components.length}</div>}
        {item.value==null && item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
      </div>
      <div>
        <div className="score-heading score-caption">
          <Typography.Text strong>Критерии</Typography.Text>
          {uniform && <Typography.Text type="secondary">Вес каждого критерия {percent(equalWeight)}</Typography.Text>}
        </div>
        <Table<RiskComponent> size="small" rowKey="id" pagination={false} dataSource={item.components}
          columns={[
            {title:'Критерий', render:(_,row)=>{
              const group = groups.find(g=>g.id===row.id);
              return <div>
                <Typography.Link onClick={()=>navigate([row.id])}>{row.name}</Typography.Link>
                {group?.damage_estimate && <div><Tag color="gold">{pilotLabel}</Tag></div>}
                {row.value==null && row.reason && <div><Typography.Text type="secondary">{row.reason}</Typography.Text></div>}
              </div>;
            }},
            {title:'Риск из 100', align:'right', className:'risk-column', render:(_,row)=>
              <ScoreBar value={row.value} label={row.name} />},
            {title:'Вес', hidden:uniform, align:'right', render:(_,row)=>percent(row.weight)},
            {title:'Потеря, баллы', align:'right', render:(_,row)=><Typography.Text strong>{scorePoints(row.contribution)}</Typography.Text>},
            {title:'', align:'right', render:(_,row)=>{
              const group = groups.find(g=>g.id===row.id);
              return <Space size={2}>
                {group && layerButton(group,true)}
                <Button type="text" size="small" icon={<RightOutlined />} aria-label={'Подробнее · '+row.name}
                  onClick={()=>navigate([row.id])} />
              </Space>;
            }},
          ]} />
      </div>
      {!!limits.length && <Collapse size="small" ghost items={[{key:'limits', label:'Результаты проверок',children:<>
        {limits.map(c=><div key={c.id}>
          {thresholdNames[c.id]} · {checks[c.status]}
        </div>)}
      </>}]} />}
    </Space>
  </Card>;
}

export default function ScenarioCriteriaPanel({result, layerId, onLayer, onNavigate}: Props) {
  const [path, setPath] = useState<string[]>([]);
  const navigated: RiskComponent[] = [];
  const summary = result.management_efficiency;
  const diagnostics = summary?.diagnostics ?? [];
  let entries: RiskComponent[] = [...result.criteria,...diagnostics];
  for (const id of path) {
    const item = entries.find(entry => entry.id === id);
    if (!item) break;
    navigated.push(item);
    entries = item.components ?? [];
  }
  const current = navigated.at(-1);
  const navigate = (next: string[]) => {setPath(next); onNavigate();};
  const layerButton = (item: RiskComponent, compact=false) => {
    if (!summary &&
        (item.id === 'investment' || navigated[0]?.id === 'investment')) return null;
    const id = result.layers.find(candidate => candidate.id === (item.layer_id ?? item.id))?.id;
    if (!id || (item!==current && id===current?.layer_id) || !hasExternalEffect(result, id)) return null;
    const active = id === layerId;
    const action = active ? 'Скрыть слой' : 'Показать слой';
    return <Button size="small" aria-label={action+' · '+item.name} aria-pressed={active}
      icon={<EyeOutlined />} type={active ? 'primary' : compact ? 'text' : 'default'}
      onClick={() => onLayer(active ? undefined : id)}>{compact ? null : action}</Button>;
  };
  const formatScore = (item: RiskComponent) => scorePoints(item.value);
  const profile = current?.operation === 'k_sd' && current.components?.length === 4 ? current.components : undefined;
  const group = (current ? navigated[0] : undefined) as RiskGroup | undefined;
  const inputs = new Set(current===group
    ? group?.indicator_links?.map(link=>link.indicator)
    : current?.indicator_ids);
  const dimensions = current===group ? group?.dimensions : undefined;
  const titleOf = (item: RiskComponent) => item.id === 'goals' ? 'Риск несоответствия целям развития' : item.name;

  const part = summary?.components.find(row=>row.id===group?.id);
  const score = group && riskScore(group);
  const inputRows = result.indicators.filter(row=>inputs.has(row.id) && row.visible!==false)
    .sort((a,b)=>(a.number || 'я').localeCompare(b.number || 'я','ru',{numeric:true}));
  const isSocial = group?.id==='social';
  const unavailable = isSocial ? entries.filter(row=>row.value==null) : [];
  const visible = entries.filter(row=>{
    if (summary && !current) return false;
    if (current===group && (group?.id==='damage' || group?.id==='land_take') &&
        inputRows.some(input=>input.id===row.id)) return false;
    if (isSocial) return row.value!=null;
    if (!summary && current?.id==='investment' && row.coverage && row.coverage.comparable < row.coverage.total) return false;
    if (current===group && group?.parks && group.value==null) return false;
    if (!summary && current?.id==='legal' && entries.length===1 && row.id==='park-preservation-1') return false;
    return true;
  });
  const areaGroups = current?.operation==='k_sd' && group?.areas
    ? Object.entries(group.areas).flatMap(([key,area])=>{
      const row = area.groups.find(g=>g.id===current.id);
      if (!row) return [];
      return [{...row,id:key,name:key==='project' ? 'Проектные кварталы' : 'Затронутые кварталы вне проекта'}];
    }) : [];
  const more = (item:RiskComponent) => <Button size="small" type="link"
    onClick={()=>navigate([...path,item.id])}>Подробнее</Button>;
  const socialTable = (rows:RiskComponent[]) => <Table size="small" rowKey="id" pagination={false}
    dataSource={rows} scroll={{x:510}} columns={[
      {title:group===current ? 'Поддержка группы' : 'Показатель', render:(_,row)=><div>
        {row.name}
        {row.value==null && row.reason && <div><Typography.Text type="secondary">{row.reason}</Typography.Text></div>}
        {row.weight!=null && <div><Typography.Text type="secondary">Вес {percent(row.weight)}</Typography.Text></div>}
      </div>},
      {title:'Исходное',align:'right',render:(_,row)=>number(row.baseline,comparisonPrecision(row.delta,4))},
      {title:'Проект',align:'right',render:(_,row)=>number(row.scenario,comparisonPrecision(row.delta,4))},
      {title:group===current ? 'Риск' : 'Изменение',align:'right',render:(_,row)=>group===current
        ? formatScore(row) : number(row.delta,comparisonPrecision(row.delta,4))},
      {title:'',render:(_,row)=>row.status!=='disabled' && (row.components?.length || row.service || row.layer_id)
        ? more(row) : null},
    ]} />;

  return <Space orientation="vertical" size="small" className="criteria-panel">
    {summary && !current && <Efficiency item={summary} groups={result.criteria} navigate={navigate} layerButton={layerButton} />}
    {!summary && !current && <Typography.Text strong>Критерии</Typography.Text>}
    {current && <>
      <div className="criteria-navigation">
        <Button type="text" aria-label="Назад" icon={<ArrowLeftOutlined />} onClick={() => navigate(path.slice(0, -1))} />
        <Breadcrumb items={[
          {title: <Button type="link" size="small" onClick={() => navigate([])}>Критерии</Button>},
          ...navigated.slice(0,-1).map((item, index) => ({title:
            <Button type="link" size="small" onClick={() => navigate(path.slice(0, index + 1))}>{titleOf(item)}</Button>})),
        ]} />
      </div>
      <Card size="small" className="scenario-criterion-card">
        <Space orientation="vertical" className="full-width">
          {group && current === group ? <>
            <div className="score-heading">
              <Space wrap><Typography.Text strong>{titleOf(group)}</Typography.Text>{riskTag(group)}</Space>
              {layerButton(current)}
            </div>
            <div>
              <div className="score-heading">
                <Typography.Text strong>Риск {scorePoints(score,true)} из 100</Typography.Text>
                {part && <Space wrap size="middle">
                  <Typography.Text type="secondary">Вес {percent(part.weight)}</Typography.Text>
                  <Typography.Text>Потеря баллов {scorePoints(part.contribution,true)}</Typography.Text>
                </Space>}
              </div>
              {score!=null && <ScoreBar showValue={false} value={score} label={titleOf(group)} />}
            </div>
            <GroupDetails item={group} result={result} />
          </> : <>
            <Space wrap>
              <Typography.Text strong>{titleOf(current)}</Typography.Text>
              {current.operation==='k_sd' && current.value!=null && <span>Риск {formatScore(current)}</span>}
              {current.weight != null && <Typography.Text type="secondary">Вес {percent(current.weight)}</Typography.Text>}
              {layerButton(current)}
            </Space>
            {current.value==null && current.reason && <Typography.Text type="secondary">{current.reason}</Typography.Text>}
            <Comparison item={current} />
            {current.comparable && current.coverage && current.coverage.comparable < current.coverage.total && <>
              <Typography.Text strong>Сопоставимая часть · {current.coverage.comparable} из {current.coverage.total} кварталов</Typography.Text>
              <Comparison item={{id:current.id,name:current.name,unit:current.unit,...current.comparable}} />
            </>}
            {current.operation!=='k_sd' && <Details item={current} result={result} />}
          </>}
          {!!inputRows.length && <Collapse size="small" key={current.id}
            defaultActiveKey={inputRows.length<=8 ? ['inputs'] : []} items={[{
              key:'inputs', label:'Исходные показатели ('+inputRows.length+')',
              children:<Table size="small" rowKey="id" pagination={false} scroll={{x:510}} dataSource={inputRows} columns={[
                {title:'Показатель', render:(_,input)=><>
                  {[input.number,input.name].filter(Boolean).join(' ')}
                  {input.unit && input.unit!=='б.р.' && ', '+input.unit} {layerButton(input,true)}
                  {input.reason && <div><Typography.Text type="secondary">{input.reason}</Typography.Text></div>}
                </>},
                ...scenarioStates.map(({value,label})=>({key:value,title:label,align:'right' as const,
                  render:(_:unknown,row:typeof inputRows[number])=>{
                    const raw=row[value];
                    const sign=value==='delta' && typeof raw==='number' && raw>0 ? '+' : '';
                    return sign+number(raw,comparisonPrecision(row.delta,row.precision ?? 3));
                  },
                })),
              ]} />,
            }]} />}
        </Space>
      </Card>
      {!!areaGroups.length && <Table size="small" rowKey="id" pagination={false} dataSource={areaGroups} scroll={{x:500}} columns={[
        {title:'Поддержка',dataIndex:'name'},
        ...scenarioStates.map(({value,label})=>({key:value,title:label,align:'right' as const,
          render:(_:unknown,row:RiskComponent)=>number(row[value],comparisonPrecision(row.delta,4))})),
        {title:'Риск',align:'right',render:(_,row)=>scorePoints(row.value)},
      ]} />}
      {profile && <div className="profile-pair">{(['baseline', 'scenario'] as const).map(profileState =>
        <SupportProfile key={profileState} name={current.name} dimensions={profile.map(item => ({
          value: typeof item[profileState] === 'number' ? item[profileState] : null, precision: 3,
        }))} stateLabel={scenarioStates.find(item => item.value === profileState)?.label} />)}</div>}
      {current.service && group?.areas && <Table size="small" rowKey="id" pagination={false}
        dataSource={Object.entries(group.areas).map(([id,area])=>{
          const kind = current.service!;
          return {id,before:area.service_totals?.baseline[kind],after:area.service_totals?.scenario[kind],
            ...area.provision?.[kind]};
        })} columns={[
          {title:'Обеспеченность',render:(_,row)=>row.id==='project' ? 'Проектные кварталы' : 'Затронутые кварталы вне проекта'},
          {title:'Исходное',align:'right',render:(_,row)=>localRatio(row.baseline,row.before)},
          {title:'Проект',align:'right',render:(_,row)=>localRatio(row.scenario,row.after)},
          {title:'Изменение',align:'right',render:(_,row)=>number(row.delta,comparisonPrecision(row.delta,4))},
        ]} />}
      {current.comparison && <PopulationAccess comparison={current.comparison} />}
    </>}
    {!!dimensions?.length && <SocialDimensions rows={dimensions} />}
    {current===group && group?.support_summary && <Collapse size="small" items={[
      {key:'all',label:'Сравнение социальных групп',children:
        <SupportComparison summary={group.support_summary} groups={group.components}/>},
      ...Object.entries(group.areas ?? {}).flatMap(([key,area])=>
        area.support_summary ? [{key,label:key==='project' ? 'Проектные кварталы' : 'Затронутые кварталы вне проекта',
          children:<SupportComparison summary={area.support_summary} groups={area.groups}/>}] : []),
    ]} />}
    {isSocial && !!visible.length && socialTable(visible)}
    {!!unavailable.length && <Collapse size="small" ghost items={[{key:'missing',
      label:'Недостаточно данных ('+unavailable.length+')', children:socialTable(unavailable)}]} />}
    {!isSocial && visible.map(item => <Card key={item.id} size="small" className="scenario-criterion-card">
      <div className="score-heading">
        <Space wrap size="small">
          <Typography.Text strong>{titleOf(item)}</Typography.Text>
          {!current && (item.status==='disabled' ? <Tag>Отключено</Tag> : pendingGoals(item) ? <Tag color="blue">В разработке</Tag> : riskTag(item as RiskGroup))}
        </Space>
        {item.status!=='disabled' && !pendingGoals(item) && <Space wrap size="small">
          {layerButton(item)}
          {(!current || hasDetails(item)) && more(item)}
        </Space>}
      </div>
      {!current ? <ScoreBar value={riskScore(item as RiskGroup)} label={titleOf(item)} /> : <>
        <Space wrap>
          {item.change_pct===undefined && (item.value!=null || (item.baseline==null && item.scenario==null)) &&
            <Typography.Text strong>{formatScore(item)}{item.value!=null && ' из 100'}</Typography.Text>}
          {item.weight != null && <Typography.Text type="secondary">Вес {percent(item.weight)}</Typography.Text>}
        </Space>
        {item.value==null && item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
        <Comparison item={item} />
      </>}
    </Card>)}
    {!current && !!diagnostics.length && <Collapse size="small" items={[{
      key:'diagnostics', label:'Дополнительные проверки', children:<Space orientation="vertical" className="full-width">
        {diagnostics.map(item=><div className="score-heading" key={item.id}>
          <Typography.Text strong>{item.name}</Typography.Text>
          <Space>{layerButton(item)}{more(item)}</Space>
        </div>)}
      </Space>,
    }]} />}
    {!entries.length && !current && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Нет оценок" />}
  </Space>;
}

export const axisLabels=['Доход','Траты','Развитие','Защищённость'];
export type SupportView='all'|'risk'|number;
const valueText=(n:number|null)=>n==null ? '—' : criterionValue(n);

export function ScenarioScore({result,detail,selected,onSelect}:{
  result:ScenarioResult; detail?:BlockDetail; selected?:boolean; onSelect?:()=>void;
}) {
  const signed=hasSignedEffects(result);
  const score=result.scopes?.assessment ? result.scopes.assessment.row.efficiency : detail?.efficiency;
  return <Flex vertical gap="small">
    <Card size="small" hoverable={!!onSelect} onClick={onSelect}
      role={onSelect?'button':undefined} tabIndex={onSelect?0:undefined}
      aria-pressed={onSelect?selected:undefined} aria-label={onSelect?'Показать эффективность по кварталам':undefined}
      onKeyDown={event=>{
        if(onSelect && (event.key==='Enter'||event.key===' ')) {
          event.preventDefault();
          onSelect();
        }
      }}>
      <Flex align="center" justify="space-between" gap="middle" className="score-heading">
        <Typography.Text strong style={{flex:'1 1 235px'}}>{efficiencyTitle}</Typography.Text>
        <Typography.Title level={3} style={{margin:0}}>{signed ? effectValue(score ?? null) : valueText(score ?? null)}</Typography.Title>
      </Flex>
      {score!=null && <ScoreBar value={score} label="Эффективность" efficiency signed={signed}/>}
    </Card>
    {detail?.reason && <Typography.Text type="secondary">{detail.reason}</Typography.Text>}
    {result.admission?.admissibility==='inadmissible' && <Tag color="red">{result.admission.admissibility_label}</Tag>}
  </Flex>;
}

const comparisonColumns=(['baseline','scenario','delta'] as const).map((side,i)=>({
  title:['Было','Стало','Изменение'][i],align:'right' as const,key:side,
  render:(_:unknown,row:ProfilePair & Pick<ProfileNode,'baseline_weight'|'scenario_weight'>)=>{
    const weight=side==='delta'?undefined:row[side==='baseline'?'baseline_weight':'scenario_weight'];
    const value=row[side];
    if(side==='delta' && value!=null)return <Typography.Text
      type={Math.abs(value)<=1e-12?undefined:value>0?'success':'danger'}>{supportDelta(value)}</Typography.Text>;
    return <>{valueText(value)}
      {weight!=null && <div><Typography.Text type="secondary">Вес {valueText(weight)}</Typography.Text></div>}</>;
  },
}));

function RiskCard({item, value, label, icon, children, signed, defaultOpen=false}:{
  item:RiskGroup; value:number|null; label:string; icon:ReactNode; children:ReactNode; signed:boolean; defaultOpen?:boolean;
}) {
  const displayValue=signed ? effectValue(value) : valueText(value);
  const [expanded,setExpanded]=useState(defaultOpen);
  const toggle=()=>setExpanded(open=>!open);
  return <Card size="small" className="block-risk">
    <Tabs size="small" styles={{header:{marginBottom:0},indicator:{display:'none'}}} onTabClick={toggle}
      tabBarExtraContent={<Space>
        <Typography.Title level={4} style={{margin:0}} aria-label={label+' '+displayValue}>{displayValue}</Typography.Title>
        <Button type="text" size="small" aria-expanded={expanded}
          aria-label={(expanded?'Свернуть':'Развернуть')+' · '+item.name}
          icon={<RightOutlined rotate={expanded?90:0}/>} onClick={toggle}/>
      </Space>}
      items={[{key:item.id,label:<Space wrap>
        {icon}
        <Typography.Text strong>{item.name}</Typography.Text>
        {item.weight!=null && <Typography.Text type="secondary">Вес {percent(item.weight)}</Typography.Text>}
      </Space>,children:<Flex vertical gap={expanded?'small':0}>
        {value!=null && <ScoreBar value={value} label={label} risk signed={signed} showValue={false}/>}
        <div hidden={!expanded}>{children}</div>
      </Flex>}]}/>
  </Card>;
}

const landAreas:Record<string,string>={project:'Проект',neighbors:'Контекст',total:'Вся зона'};
function LandComparison({item}:{item:RiskGroup}) {
  return <Flex vertical gap="small">
    {item.reason && <Typography.Text type="secondary">{item.reason}</Typography.Text>}
    <Table<RiskComponent> className="land-comparison" size="small" rowKey="id" pagination={false}
      dataSource={Object.keys(landAreas).flatMap(id=>item.components.filter(row=>row.id===id))} columns={[
        {title:'млн ₽',render:(_,row)=><>
          {landAreas[row.id] ?? row.name}
          {item.area_weights?.[row.id]!=null && <div><Typography.Text type="secondary">
            Вес {percent(item.area_weights[row.id])}
          </Typography.Text></div>}
        </>},
        {title:'Было',align:'right',render:(_,row)=>millions(row.baseline)},
        {title:'Стало',align:'right',render:(_,row)=>millions(row.scenario)},
        {title:'Изменение',align:'right',render:(_,row)=>{
          const delta=row.delta;
          if(typeof delta!=='number')return '—';
          return <Typography.Text type={delta>0?'success':delta<0?'danger':undefined}>
            {millions(delta,true)}
            {row.change_pct!=null && <div>{supportDelta(row.change_pct)}&nbsp;%</div>}
          </Typography.Text>;
        }},
      ]}/>
  </Flex>;
}

interface BlockProps {
  activeCriterion?:string;
  onCriterionLayer:(id?:string)=>void;
  supportView:SupportView;
  onSupportView:(value:SupportView)=>void;
  result:ScenarioResult;
  detail:BlockDetail;
  groupId:string;
  onGroup:(id:string)=>void;
  onLayer?:()=>void;
  selectedInput?:string;
  onInput:(id:string)=>void;
}

export function BlockCriteria({result,detail,groupId,onGroup,onLayer,onInput,selectedInput,supportView,onSupportView,
                               activeCriterion,onCriterionLayer}:BlockProps) {
  const environment=result.criteria.find(row=>row.id==='environment');
  const environmentalEffect=result.scopes?.assessment?.row.environment;
  const selectEnvironment=(id:string)=>{
    onCriterionLayer(id);
    onLayer?.();
  };
  const economic=result.criteria.find(row=>row.id==='investment');
  const economicRisk=result.scopes?.assessment?.row.investment;
  const group=detail.groups.find(row=>row.id===groupId);
  const social=result.criteria.find(row=>row.id==='social_damage');
  if (!social) return <Empty/>;
  const axes=group?.children ?? detail.axes;
  const assessment=result.scopes?.assessment;
  const totalRisk=assessment ? assessment.row.social_damage : detail.risk;
  const risk=typeof totalRisk==='number' ? totalRisk : null;
  const groupRisk=group?.risk ?? null;
  const siteLabel=result.passport.block_ids.length===1 ? 'квартал '+result.passport.block_ids[0]!.replace(/^block:/,'') : 'участок';
  const signed=hasSignedEffects(result);
  const mapLabel=signed?'Эффект на карте':'Риск на карте';
  const groupLabel=signed?'Эффект для группы':'Риск для группы';
  const riskLabel=social.name+' · '+(assessment ? 'весь сценарий' : siteLabel);
  const rows=supportRows(detail,groupId,supportView,axisLabels);
  const profiles=[{value:'',label:'Общий профиль'},...detail.groups.map(row=>({value:row.id,label:row.name}))];
  const index=profiles.findIndex(option=>option.value===groupId);
  const previous=profiles[index-1], next=profiles[index+1];
  const toggle=(view:SupportView,element:HTMLElement)=>{
    const opening=typeof view==='number' && (view!==supportView || !!activeCriterion);
    onSupportView(opening ? view : 'all');
    if(opening)requestAnimationFrame(()=>{
      if(element.getBoundingClientRect().top>window.innerHeight-180)
        element.scrollIntoView({block:'center'});
    });
  };
  const show=(view:SupportView)=>{
    onSupportView(!activeCriterion && view===supportView?'all':view);
    onLayer?.();
  };
  const profile=<Flex vertical gap="middle" className="block-profile">
    <Flex vertical gap="small">
      <Flex align="center" gap="small" wrap>
        <Space.Compact style={{flex:'1 1 315px',minWidth:0}}>
          <Button aria-label="Предыдущий профиль" icon={<LeftOutlined/>} disabled={!previous}
            onClick={()=>previous && onGroup(previous.value)}/>
          <Select aria-label="Социальная группа" style={{flex:1,minWidth:0}}
            value={groupId} onChange={onGroup} options={profiles} virtual={false}/>
          <Button aria-label="Следующий профиль" icon={<RightOutlined/>} disabled={!next}
            onClick={()=>next && onGroup(next.value)}/>
        </Space.Compact>
        {result.scopes && <Button color="primary" variant={!activeCriterion && supportView==='risk'?'solid':'filled'}
          aria-pressed={!activeCriterion && supportView==='risk'} icon={<EyeOutlined/>}
          onClick={()=>show('risk')}>{mapLabel}</Button>}
      </Flex>
      {!group && detail.known<detail.groups.length && detail.known>0 &&
        <Typography.Text type="secondary">Сопоставимо {detail.known} из {detail.groups.length} групп</Typography.Text>}
      {group?.reason && <Typography.Text type="secondary">{group.reason}</Typography.Text>}
      {group && <div aria-live="polite">
        <Flex align="center" justify="space-between">
          <Typography.Text>{groupLabel} · {siteLabel}</Typography.Text>
          <Typography.Text strong>{signed ? effectValue(groupRisk) : valueText(groupRisk)}</Typography.Text>
        </Flex>
        {groupRisk!=null && <ScoreBar signed={signed} label={groupLabel} value={groupRisk} risk showValue={false}/>}
      </div>}
    </Flex>
    <Flex vertical gap="small">
      {(group || detail.known>0) && <SupportProfile name={group?.name ?? 'Все группы'}
        stateLabel={siteLabel}
        before={axes.map(a=>a.baseline)} dimensions={axes.map(a=>({value:a.scenario,precision:3}))}/>}
      <Table<SupportRow> size="small" expandable={{childrenColumnName:'unused'}} rowKey="id" pagination={false} dataSource={rows}
        rowClassName={row=>!activeCriterion && (selectedInput?row.id===selectedInput:row.view===supportView)?'ant-table-row-selected':''}
        onRow={row=>row.view==null ? (row.layer_id ? {
          style:{cursor:'pointer'},onClick:()=>onInput(row.id),
        } : {}) : {
          style:{cursor:'pointer'},onClick:event=>toggle(row.view!,event.currentTarget),
        }}
        columns={[
          {title:'Тип времяпровождения',render:(_,row)=>{
            const view=row.view;
            if(view==null)return <div style={{paddingInlineStart:24}}>
              {row.layer_id ? <Button type="link" size="small" className="profile-link"
                aria-pressed={selectedInput===row.id}
                onClick={event=>{event.stopPropagation();onInput(row.id);}}>{row.name}</Button> : <Typography.Text type="secondary">{row.name}</Typography.Text>}
            </div>;
            const active=!activeCriterion && supportView===view;
            return <Button type="text" size="small" className="profile-link"
              aria-pressed={active && !selectedInput} aria-expanded={view==='all'?undefined:active}
              icon={view==='all'?undefined:<RightOutlined aria-hidden rotate={active?90:0}/>}
              onClick={event=>{event.stopPropagation();toggle(view,event.currentTarget);}}>
              <Typography.Text strong={active}>{row.name}</Typography.Text>
            </Button>;
          }},
          ...comparisonColumns,
        ]}/>
    </Flex>
  </Flex>;
  return <Flex vertical gap="small">
    {economic && <RiskCard signed={signed} item={economic} value={typeof economicRisk==='number'?economicRisk:null}
      label={economic.name} icon={<FundOutlined aria-hidden style={{fontSize:18}}/>}>
      <Flex vertical gap="small">
        <Flex align="center" justify="space-between" gap="small" wrap>
          <Typography.Text strong>Капитализация земли</Typography.Text>
          <Space wrap>
            {['land_change_pct','investment'].map(id=>{
              const active=activeCriterion===id;
              return <Button key={id} color="primary" variant={active?'solid':'filled'} aria-pressed={active}
                disabled={!economic.components.some(row=>row.coverage?.comparable)}
                icon={<EyeOutlined/>} onClick={()=>{onCriterionLayer(active?undefined:id);onLayer?.();}}>
                {id==='investment'?mapLabel:'Изменение на карте'}
              </Button>;
            })}
          </Space>
        </Flex>
        <LandComparison item={economic}/>
      </Flex>
    </RiskCard>}
    {environment && <RiskCard signed={signed} item={environment} label={environment.name}
      value={typeof environmentalEffect==='number'?environmentalEffect:null}
      icon={<EnvironmentOutlined aria-hidden style={{fontSize:18}}/>}>
      <Flex vertical gap="small" className="block-profile">
        <Flex justify="end">
          <Button color="primary" variant={activeCriterion===environment.id?'solid':'filled'}
            aria-pressed={activeCriterion===environment.id} icon={<EyeOutlined/>}
            onClick={()=>selectEnvironment(environment.id)}>{mapLabel}</Button>
        </Flex>
        <Table<RiskComponent> size="small" pagination={false} rowKey="id" dataSource={environment.components}
          expandable={{childrenColumnName:'components',indentSize:12}}
          rowClassName={row=>activeCriterion===row.id?'ant-table-row-selected':''}
          onRow={row=>({style:{cursor:'pointer'},onClick:()=>selectEnvironment(row.layer_id ?? row.id)})}
          columns={[
            {title:'Показатель',render:(_,row)=>row.layer_id && row.layer_id!==row.id
              ? <Typography.Text>{row.name} · {percent(row.weight)}</Typography.Text>
              : <Button type="link" size="small" className="profile-link"
              aria-pressed={activeCriterion===row.id}
              onClick={event=>{event.stopPropagation();selectEnvironment(row.id);}}>
              {row.name}, {row.unit}
            </Button>},
            {title:'Было',align:'right',render:(_,row)=>number(row.baseline,3)},
            {title:'Стало',align:'right',render:(_,row)=>number(row.scenario,3)},
            {title:'Эффект',align:'right',render:(_,row)=><Typography.Text
              type={!row.value?undefined:row.value>0?'success':'danger'}>{effectValue(row.value ?? null)}</Typography.Text>},
          ]}/>
      </Flex>
    </RiskCard>}
    <RiskCard signed={signed} item={social} value={risk} label={riskLabel} defaultOpen
      icon={<TeamOutlined aria-hidden style={{fontSize:18}}/>}>{profile}</RiskCard>
  </Flex>;
}
