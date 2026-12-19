import { useState } from 'react';
import { Alert, Button, Card, Collapse, Flex, Select, Space, Table, Typography } from 'antd';
import { api, errorMessage, scenarioStates } from './api';
import type { ScenarioBaseline, ScenarioResult } from './api';
import { number } from './format';

const projects = [
  {baseline:'city', value:'block-5479.geojson', block:'block:5479',
    label:'Квартал 5479 · новая застройка и сервисы'},
  {baseline:'city', value:'block-5479-10000.geojson', block:'block:5479',
    label:'Квартал 5479 · дом на 10 000 жителей без сервисов'},
];

interface Props {
  baseline: ScenarioBaseline;
  onResult: (result: ScenarioResult) => void;
  pending: boolean;
  onPending: (pending: boolean) => void;
}

export function BuildingComparison({result, onOpenMap}: {result: ScenarioResult; onOpenMap?: () => void}) {
  const rows = [
    {id:'blocks:building_count', label:'Здания'},
    {id:'blocks:footprint_area', label:'Площадь застройки, м²'},
    {id:'floor_area', label:'Поэтажная площадь, м²'},
    {id:'population', label:'Население, чел.'},
  ].filter(row=>result.block_layers[row.id]);
  const ids = result.passport.block_ids;
  return <Card size="small" title={result.name}>
    <Space orientation="vertical" className="full-width" size="middle">
      {onOpenMap && <Button onClick={onOpenMap}>Показать на карте</Button>}
      <Collapse size="small" ghost items={[{
        key:'buildings', label:'Сравнение застройки',
        children:<Table size="small" rowKey="id" pagination={false} dataSource={rows} scroll={{x:480}} columns={[
          {title:ids.map(id=>id.replace(/^block:/, '№ ')).join(', '), dataIndex:'label'},
          ...scenarioStates.map(({value, label})=>({
            title:label, key:value, align:'right' as const, render:(_:unknown, row:typeof rows[number])=>{
              const values=ids.map(id=>result.block_layers[row.id]?.[id]?.[value]);
              if (values.some(v=>v==null)) return '—';
              const total=values.reduce<number>((sum,v)=>sum+(v ?? 0),0);
              return (value==='delta' && total>0 ? '+' : '')+number(total,0);
            },
          })),
        ]} />,
      }]} />
    </Space>
  </Card>;
}

export default function ScenarioPanel({baseline, onResult, pending, onPending}: Props) {
  const [error, setError] = useState<string>();
  const [selected,setSelected]=useState<string>();
  const options=projects.filter(item=>item.baseline===baseline.id);
  const project=options.find(item=>item.value===selected);
  async function calculate() {
    if (pending || !project) return;
    setError(undefined);
    onPending(true);
    try {
      const response = await fetch('/'+project.value);
      if (!response.ok) throw new Error('Не удалось загрузить готовую застройку.');
      const buildings = new File([await response.blob()], project.value, {type:'application/geo+json'});
      const task = await api.createAssignment(baseline.id, [project.block]);
      onResult(await api.createScenario(task, project.label, buildings));
    } catch (reason) {setError(errorMessage(reason));}
    finally {onPending(false);}
  }

  return <Flex vertical gap="middle">
    <Flex vertical gap="small">
      <Typography.Text strong><label htmlFor="scenario-choice">Сценарий</label></Typography.Text>
      <Select id="scenario-choice" placeholder={options.length?'Выберите сценарий':'Нет готовых сценариев'}
        value={selected} options={options} disabled={pending || !options.length}
        virtual={false} onChange={value=>{setSelected(value);setError(undefined);}}/>
    </Flex>
    <Button type="primary" block disabled={!project} loading={pending}
      onClick={()=>void calculate()}>{pending ? 'Открываем сценарий…' : 'Открыть'}</Button>
    {error && <Alert type="error" title={error}/>}
  </Flex>;
}
