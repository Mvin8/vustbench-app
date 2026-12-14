import { Card, Space, Tag, Typography } from 'antd';
import type { City, Indicator } from './api';

interface Props {
  city?: City;
  indicators: Indicator[];
}

export default function TerritoryPanel({city, indicators}: Props) {
  const calculated = indicators.filter(item => item.value !== null).length;

  return <Card size="small" title={city?.name ?? 'Санкт-Петербург'}>
    <Space orientation="vertical" className="full-width">
      <Tag color="blue">Набор по умолчанию</Tag>
      {indicators.some(item => item.is_synthetic) && <Typography.Text>Городские данные с синтетическим дополнением</Typography.Text>}
      <Typography.Text>Рассчитано показателей {calculated} из {indicators.length}</Typography.Text>
    </Space>
  </Card>;
}
