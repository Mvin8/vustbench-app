import { useEffect, useState } from 'react';
import { Alert, Button, Select, Space, Typography } from 'antd';
import { api, errorMessage, isAbort } from './api';
import type { Indicator, ScenarioBaseline } from './api';

interface Props {
  baseline?: ScenarioBaseline;
  onBaseline: (baseline: ScenarioBaseline) => void;
  indicators: Indicator[];
  disabled: boolean;
}

export default function TerritoryPanel({baseline, onBaseline, indicators, disabled}: Props) {
  const [models, setModels] = useState<ScenarioBaseline[]>([]);
  const [error, setError] = useState<string>();
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError(undefined);
    api.scenarioBaselines(controller.signal).then(({items}) => {
      if (controller.signal.aborted) return;
      const cities = items.filter(item => !item.is_synthetic && item.id !== 'demo');
      setModels(cities);
      if (!cities.length) setError('Нет доступных моделей города.');
    }).catch(reason => {if (!isAbort(reason)) setError(errorMessage(reason));});
    return () => controller.abort();
  }, [retry]);

  useEffect(() => {
    if (baseline) return;
    const initial = models.find(item => item.id === 'city');
    if (initial) onBaseline(initial);
  }, [models, baseline, onBaseline]);

  return <Space orientation="vertical" className="full-width">
      <Typography.Text strong><label htmlFor="scenario-baseline">Модель города</label></Typography.Text>
      <Select id="scenario-baseline" className="full-width" placeholder="Выберите модель города"
        loading={!models.length && !error} disabled={disabled} value={baseline?.id}
        options={models.map(item => ({value: item.id, label: item.name, model: item}))}
        onChange={(_, option) => {if (option && !Array.isArray(option)) onBaseline(option.model);}} />
      {error && <Alert type="error" title={error}
        action={<Button size="small" onClick={()=>setRetry(value=>value+1)}>Повторить</Button>} />}
      {baseline?.id === 'city' && !!indicators.length && <>
        {indicators.some(item => item.is_synthetic) && <Typography.Text>Часть данных синтетическая</Typography.Text>}
        <Typography.Text type="secondary">Рассчитано показателей · {indicators.filter(item => item.value !== null).length} из {indicators.length}</Typography.Text>
      </>}
    </Space>;
}
