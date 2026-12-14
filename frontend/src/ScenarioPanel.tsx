import { useEffect, useState } from 'react';
import { Alert, Button, Card, Input, Select, Space, Tag, Typography, Upload } from 'antd';
import { DeleteOutlined, DownloadOutlined, UploadOutlined } from '@ant-design/icons';
import { api, assignmentDownload, errorMessage, isAbort, scenarioDownload } from './api';
import type { ScenarioAssignment, ScenarioBaseline, ScenarioFile, ScenarioFiles, ScenarioResult } from './api';
import { syntheticInputsLabel } from './metric';

const fileFields: {role: ScenarioFile; label: string}[] = [
  {role: 'buildings', label: 'Здания'},
  {role: 'aggregates', label: 'Квартальные агрегаты'},
  {role: 'services', label: 'Сервисы'},
  {role: 'zones', label: 'Функциональные зоны'},
  {role: 'roads', label: 'Дороги'},
  {role: 'assessment', label: 'Входы оценки'},
];
const readyScenarioName = 'Готовый сценарий';
const fullExample: ScenarioFile[] = ['buildings', 'services', 'roads', 'assessment'];

async function loadExample(roles: ScenarioFile[]): Promise<ScenarioFiles> {
  const entries = await Promise.all(roles.map(async role => [role, await api.scenarioExample(role)] as const));
  return Object.fromEntries(entries);
}

interface Props {
  baseline?: ScenarioBaseline;
  onBaseline: (baseline?: ScenarioBaseline) => void;
  blockIds: string[];
  onBlocks: (ids: string[]) => void;
  result?: ScenarioResult;
  onResult: (result?: ScenarioResult) => void;
  onOpenMap?: () => void;
}

export default function ScenarioPanel({baseline, onBaseline, blockIds, onBlocks, result, onResult, onOpenMap}: Props) {
  const [baselines, setBaselines] = useState<ScenarioBaseline[]>([]);
  const [loadingBaselines, setLoadingBaselines] = useState(true);
  const [baselineError, setBaselineError] = useState<string>();
  const [requested, setRequested] = useState<{assignment: ScenarioAssignment; blockIds: string[]}>();
  const [name, setName] = useState('');
  const [files, setFiles] = useState<ScenarioFiles>({});
  const [pending, setPending] = useState<'assignment' | 'scenario' | 'example' | 'ready'>();
  const [readyResult, setReadyResult] = useState<ScenarioResult>();
  const [error, setError] = useState<string>();
  const [retry, setRetry] = useState(0);
  const assignment = requested && requested.assignment.baseline_id === baseline?.id
    && requested.blockIds.length === blockIds.length && blockIds.every(id => requested.blockIds.includes(id))
    ? requested.assignment : undefined;
  const demo = baselines.find(item => item.id === 'demo');
  const readyIsOpen = result !== undefined && result.id === readyResult?.id;

  useEffect(() => {
    const controller = new AbortController();
    setLoadingBaselines(true);
    setBaselineError(undefined);
    api.scenarioBaselines(controller.signal).then(data => setBaselines(data.items))
      .catch(reason => {if (!isAbort(reason)) setBaselineError(errorMessage(reason));})
      .finally(() => {if (!controller.signal.aborted) setLoadingBaselines(false);});
    return () => controller.abort();
  }, [retry]);

  const createAssignment = async () => {
    if (!baseline || !blockIds.length) return;
    setPending('assignment');
    setError(undefined);
    try {setRequested({assignment: await api.createAssignment(baseline.id, blockIds), blockIds});}
    catch (reason) {setError(errorMessage(reason));}
    finally {setPending(undefined);}
  };

  const createScenario = async () => {
    if (!assignment || (!files.buildings && !files.aggregates && !files.zones)) return;
    setPending('scenario');
    setError(undefined);
    try {onResult(await api.createScenario(assignment, name.trim(), files));}
    catch (reason) {setError(errorMessage(reason));}
    finally {setPending(undefined);}
  };

  const prepareExample = async (full: boolean) => {
    setPending('example');
    setError(undefined);
    try {
      setFiles(await loadExample(full ? fullExample : ['buildings']));
      setName('Контрольный сценарий');
    } catch (reason) {setError(errorMessage(reason));}
    finally {setPending(undefined);}
  };

  const openReadyScenario = async () => {
    setError(undefined);
    if (readyResult) {onResult(readyResult); return;}
    if (!demo?.example_block_ids?.length) return;
    setPending('ready');
    try {
      const [task, inputs] = await Promise.all([
        api.createAssignment(demo.id, demo.example_block_ids),
        loadExample(fullExample),
      ]);
      const evaluation = await api.createScenario(task, readyScenarioName, inputs);
      setReadyResult(evaluation);
      onResult(evaluation);
    } catch (reason) {setError(errorMessage(reason));}
    finally {setPending(undefined);}
  };

  const downloadBlocks = () => {
    if (!assignment) return;
    const anchor = document.createElement('a');
    anchor.href = URL.createObjectURL(new Blob([JSON.stringify(assignment.blocks)], {type: 'application/geo+json'}));
    anchor.download = `blocks-${assignment.id}.geojson`;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(anchor.href), 1000);
  };

  const resultActions = result && <>
    <Button href={scenarioDownload(result.id)}>Скачать результат JSON</Button>
    <Button onClick={() => onResult()}>Закрыть сравнение</Button>
  </>;

  return <Space orientation="vertical" size="middle" className="full-width">
    <Card size="small" title={readyScenarioName} extra={<Tag color="gold">{syntheticInputsLabel}</Tag>}>
      <Space wrap>
        <Button type="primary" loading={pending === 'ready'}
          disabled={!!pending || (!readyResult && !demo?.example_block_ids?.length)}
          onClick={() => void openReadyScenario()}>Посмотреть расчёт</Button>
        {readyIsOpen && resultActions}
      </Space>
    </Card>
    <Card size="small" title="Задание для сценария">
      <Space orientation="vertical" className="full-width">
        <div>
          <label htmlFor="scenario-baseline" className="field-label">Исходная территория</label>
          <Select id="scenario-baseline" className="full-width" placeholder="Выберите территорию" allowClear
            loading={loadingBaselines} disabled={!!pending} value={baseline?.id}
            options={baselines.map(item => ({value: item.id, label: item.is_synthetic ? `${item.name} · ${syntheticInputsLabel.toLowerCase()}` : item.name}))}
            onChange={id => {
              onBaseline(baselines.find(item => item.id === id));
              setRequested(undefined);
              setFiles({});
              setName('');
              setError(undefined);
            }} />
        </div>
        {baselineError && <Alert type="error" title={baselineError}
          action={<Button size="small" onClick={() => setRetry(value => value + 1)}>Повторить</Button>} />}
        {baseline && <>
          <div>
            <label htmlFor="scenario-blocks" className="field-label">Кварталы задания</label>
            <Select id="scenario-blocks" mode="tags" className="full-width" value={blockIds} options={[]}
              open={false} tokenSeparators={[',']} disabled={!!pending}
              placeholder="Выберите на карте или введите ID" onChange={values => onBlocks([...new Set(values.map(id => id.trim()).filter(Boolean))])} />
          </div>
          {onOpenMap && <Button onClick={onOpenMap}>Выбрать на карте</Button>}
          {assignment ? <Space wrap>
            <Button icon={<DownloadOutlined />} onClick={downloadBlocks}>Кварталы GeoJSON</Button>
            <Button href={assignmentDownload(assignment.id)}>Паспорт JSON</Button>
          </Space> : <Button type="primary" disabled={!blockIds.length || !!pending} loading={pending === 'assignment'}
            onClick={() => void createAssignment()}>Создать задание</Button>}
        </>}
      </Space>
    </Card>
    {assignment && <Card size="small" title="Сценарий застройки">
      <Space orientation="vertical" size="middle" className="full-width">
        <label className="field-label">Название сценария
          <Input value={name} disabled={!!pending} maxLength={100} onChange={event => setName(event.target.value)} />
        </label>
        <Typography.Text>Загрузите здания GeoJSON, квартальные агрегаты или функциональные зоны. Остальные слои можно приложить отдельно.</Typography.Text>
        {fileFields.filter(({role}) => role !== 'zones' || baseline?.id !== 'demo').map(({role, label}) => <Space wrap key={role}>
          <Upload accept=".json,.geojson,application/json,application/geo+json" showUploadList={false} disabled={!!pending}
            beforeUpload={file => {setFiles(previous => ({...previous, [role]: file})); return false;}}>
            <Button icon={<UploadOutlined />}>{label}</Button>
          </Upload>
          {files[role] && <><Typography.Text>{files[role]?.name}</Typography.Text><Button type="text" icon={<DeleteOutlined />}
            aria-label={`Убрать файл «${label}»`} disabled={!!pending} onClick={() => setFiles(previous => ({...previous, [role]: undefined}))} /></>}
        </Space>)}
        {baseline?.id === 'demo' && <Space wrap>
          <Button size="small" disabled={!!pending} onClick={() => void prepareExample(false)}>Контрольные здания</Button>
          <Button size="small" disabled={!!pending} onClick={() => void prepareExample(true)}>Полный контрольный пример</Button>
        </Space>}
        <Button type="primary" loading={pending === 'scenario'} disabled={!!pending || (!files.buildings && !files.aggregates && !files.zones)}
          onClick={() => void createScenario()}>Рассчитать сценарий</Button>
      </Space>
    </Card>}
    {error && <Alert type="error" title={error} />}
    {result && !readyIsOpen && <Card size="small" title={result.name} extra={result.is_synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}>
      <Space wrap>
        <Button onClick={() => onResult(result)}>Открыть сравнение</Button>
        {resultActions}
      </Space>
    </Card>}
  </Space>;
}
