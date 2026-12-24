import { useEffect, useState } from 'react';
import { Alert, Button, Card, Collapse, Flex, Progress, Select, Space, Table, Typography } from 'antd';
import { api, errorMessage, scenarioStates } from './api';
import type { ScenarioBaseline, ScenarioProgress, ScenarioResult } from './api';
import { number } from './format';

const projects = [
  {baseline:'city', value:'block-5479-10000.geojson', block:'block:5479',
    label:'Квартал 5479 · дом на 10 000 жителей без сервисов'},
];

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

export function useScenarioLaunch(baseline:ScenarioBaseline|undefined, onResult:(result:ScenarioResult)=>void) {
  const [error, setError] = useState<string>();
  const [selected,setSelected]=useState<string>();
  const [progress,setProgress]=useState<ScenarioProgress>();
  const [progressId,setProgressId]=useState<string>();
  useEffect(()=>{
    if(!progressId)return;
    const controller=new AbortController();
    let timer:number;
    async function poll(id:string) {
      try {
        const next=await api.scenarioProgress(id,controller.signal);
        if(next && !controller.signal.aborted)setProgress(next);
      } catch {
        // Ошибку самого расчёта возвращает запрос сценария.
      }
      if(!controller.signal.aborted)timer=window.setTimeout(()=>void poll(id),1000);
    }
    void poll(progressId);
    return ()=>{controller.abort();window.clearTimeout(timer);};
  },[progressId]);
  useEffect(()=>{
    setSelected(undefined);
    setError(undefined);
  },[baseline?.id]);
  const options=projects.filter(item=>item.baseline===baseline?.id);
  const project=options.find(item=>item.value===selected);
  async function calculate() {
    if (progress || !project || !baseline) return;
    setError(undefined);
    setProgress({stage:"Загрузка застройки",percent:0});
    try {
      const response = await fetch('/'+project.value);
      if (!response.ok) throw new Error('Не удалось загрузить готовую застройку.');
      const buildings = new File([await response.blob()], project.value, {type:'application/geo+json'});
      setProgress({stage:"Подготовка задания",percent:1});
      const task = await api.createAssignment(baseline.id, [project.block]);
      const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
      setProgressId(id);
      setProgress({stage:"Загрузка проекта",percent:2});
      const result=await api.createScenario(task,project.label,buildings,undefined,false,id);
      onResult(result);
    } catch (reason) {setError(errorMessage(reason));}
    finally {setProgressId(undefined);setProgress(undefined);}
  }

  return {options,selected,setSelected,error,setError,progress,calculate};
}

export default function ScenarioPanel({options,selected,setSelected,error,setError,progress,calculate}:
  ReturnType<typeof useScenarioLaunch>) {
  const pending=!!progress;
  const stage=progress?.current ?? progress;
  return <Flex vertical gap="middle">
    <Flex vertical gap="small">
      <Typography.Text strong><label htmlFor="scenario-choice">Сценарий</label></Typography.Text>
      <Select id="scenario-choice" placeholder={options.length?'Выберите сценарий':'Нет готовых сценариев'}
        value={selected} options={options} disabled={pending || !options.length}
        virtual={false} onChange={value=>{setSelected(value);setError(undefined);}}/>
    </Flex>
    <Button type="primary" block disabled={!selected} loading={pending}
      onClick={()=>void calculate()}>{pending ? 'Открываем сценарий…' : 'Открыть'}</Button>
    {progress && <Flex vertical gap={4} role="status" aria-live="polite">
      {progress.current && <Typography.Text type="secondary">В очереди. Сейчас выполняется предыдущий расчёт</Typography.Text>}
      {stage?.criterion && <Typography.Text strong>{stage.criterion}</Typography.Text>}
      <Typography.Text>{stage?.stage}</Typography.Text>
      <Progress percent={progress.percent} aria-label="Ход расчёта" status="active"/>
    </Flex>}
    {error && <Alert type="error" title={error}/>}
  </Flex>;
}
