import { useState } from 'react';
import { Alert, Button, Card, Collapse, Segmented, Select, Space, Table, Tag, Typography, Upload } from 'antd';
import { DownloadOutlined, UploadOutlined } from '@ant-design/icons';
import { api, errorMessage, scenarioDownload, scenarioStates } from './api';
import type { ScenarioBaseline, ScenarioResult, ScenarioState } from './api';
import { syntheticInputsLabel } from './metric';
import { number } from './format';

const examples = [
  {value:'admiralty.geojson', label:'Главное Адмиралтейство · 12 корпусов',
    name:'Адмиралтейство · генерация зданий', block:'block:4528', description:'Квартал 4528 у Главного штаба ВМФ. В корпусах по 2–5 этажей. Всего 12 сервисов.'},
  {value:'warehouses-4671.geojson', label:'Квартал 4671 · 20 складских корпусов',
    name:'Квартал 4671 · складская застройка', block:'block:4671', description:'По условиям теста здания не должны занимать свободные участки парков.'},
];

interface Props {
  baseline: ScenarioBaseline;
  blockIds: string[];
  onBlocks: (ids: string[]) => void;
  result?: ScenarioResult;
  onResult: (result?: ScenarioResult) => void;
  onOpenMap?: () => void;
  state: ScenarioState;
  onState: (state: ScenarioState) => void;
  pending?: 'example' | 'project';
  onPending: (action?: 'example' | 'project') => void;
}

function BuildingComparison({result, state, onState, onOpenMap}: Props & {result: ScenarioResult}) {
  const rows = [
    {id:'blocks:building_count', label:'Здания'},
    {id:'blocks:footprint_area', label:'Площадь застройки, м²'},
    {id:'floor_area', label:'Поэтажная площадь, м²'},
    {id:'population', label:'Население, чел.'},
  ].filter(row=>result.block_layers[row.id]);
  const ids = result.passport.block_ids;
  return <Card size="small" title={result.name} extra={result.is_synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}>
    <Space orientation="vertical" className="full-width" size="middle">
      <Segmented block aria-label="Состояние застройки" options={scenarioStates} value={state} onChange={onState} />
      {onOpenMap && <Button onClick={onOpenMap}>Показать на карте</Button>}
      <Collapse size="small" ghost items={[{
        key:'buildings', label:'Сравнение застройки',
        extra:<Button type="link" size="small" icon={<DownloadOutlined />} href={scenarioDownload(result.id)}
          onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}>Скачать JSON</Button>,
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

export default function ScenarioPanel(props: Props) {
  const {baseline, blockIds, onBlocks, result, onResult, onOpenMap, pending, onPending} = props;
  const [file, setFile] = useState<File>();
  const [error, setError] = useState<string>();
  const [project, setProject] = useState(examples[0]!);

  async function calculate(example: boolean) {
    if (pending) return;
    setError(undefined);
    onPending(example ? 'example' : 'project');
    try {
      let buildings = file;
      if (example) {
        const response = await fetch('/'+project.value);
        if (!response.ok) throw new Error('Не удалось загрузить готовую застройку.');
        buildings = new File([await response.blob()], project.value, {type:'application/geo+json'});
      }
      if (!buildings) return;
      let profile: unknown;
      try {
        profile = JSON.parse(await buildings.text())?.test_profile;
      } catch {
        throw new Error('В файле зданий некорректный JSON.');
      }
      if (profile != null && profile !== 'park-preservation-1') throw new Error('Неизвестный тестовый профиль.');
      const task = await api.createAssignment(baseline.id, example ? [project.block] : blockIds, profile ?? undefined);
      const name = example ? project.name : buildings.name.replace(/\.geojson$/i, '').slice(0,100);
      onResult(await api.createScenario(task, name, buildings));
      setFile(undefined);
    } catch (reason) {setError(errorMessage(reason));}
    finally {onPending();}
  }

  if (result) return <BuildingComparison {...props} result={result} />;

  return <Space orientation="vertical" size="middle" className="full-width">
    {baseline.id === 'city' && <Card size="small" title={<label htmlFor="ready-scenario">Готовый сценарий</label>} extra={<Tag color="gold">{syntheticInputsLabel}</Tag>}>
      <Space orientation="vertical" className="full-width">
        <Select id="ready-scenario" className="full-width" disabled={!!pending}
          value={project.value} options={examples}
          onChange={(_, option)=>{if (option && !Array.isArray(option)) {setProject(option);setError(undefined);}}} />
        <Typography.Text>{project.description}</Typography.Text>
        <Space wrap>
          <Button type="primary" loading={pending === 'example'} disabled={!!pending}
            onClick={()=>void calculate(true)}>Посмотреть расчёт</Button>
          <Button icon={<DownloadOutlined />} href={'/'+project.value} download={project.value}>Скачать здания GeoJSON</Button>
        </Space>
      </Space>
    </Card>}
    <Card size="small" title="Генерация зданий">
      <Space orientation="vertical" className="full-width">
        <div>
          <label htmlFor="scenario-blocks" className="field-label">Кварталы</label>
          <Select id="scenario-blocks" mode="tags" className="full-width" value={blockIds} options={[]}
            open={false} tokenSeparators={[',']} disabled={!!pending}
            placeholder="Выберите на карте или введите номер" onChange={values => {
              const ids = values.map(id=>id.trim()).filter(Boolean).map(id=>/^\d+$/.test(id) ? 'block:'+id : id);
              onBlocks([...new Set(ids)]);
            }} />
        </div>
        {onOpenMap && <Button onClick={onOpenMap}>Выбрать на карте</Button>}
        <Upload accept=".geojson" disabled={!!pending || !blockIds.length} maxCount={1}
          beforeUpload={input=>{
            if (!/\.geojson$/i.test(input.name)) {
              setError('Выберите файл зданий с расширением .geojson.');
              return Upload.LIST_IGNORE;
            } else {
              setError(undefined);
              setFile(input);
            }
            return false;
          }}
          onRemove={()=>{setFile(undefined);setError(undefined);}}>
          <Button icon={<UploadOutlined />} disabled={!!pending || !blockIds.length}>Загрузить здания GeoJSON</Button>
        </Upload>
        {file && <Button type="primary" loading={pending==='project'} disabled={!!pending}
          onClick={()=>void calculate(false)}>Рассчитать сценарий</Button>}
      </Space>
    </Card>
    {error && <Alert type="error" title={error} />}
  </Space>;
}
