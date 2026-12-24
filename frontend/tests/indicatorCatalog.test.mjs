import assert from 'node:assert/strict';
import test from 'node:test';
import { criterionFacts, millions, number } from '../src/format.ts';
import { criterionValue, effectValue, hasSignedEffects, hasDetails, indicatorValue, indicatorBasisLabel, scorePoints, serviceBar, supportDelta } from '../src/metric.ts';
import { supportRows, profileInputs, changedBlocks, changedFeatures, cityIndicators, indicatorSections, hasExternalEffect, provisionCascade, scenarioMapStyle, scenarioIndicators } from '../src/indicatorCatalog.ts';

test('Капитализация показана в млн ₽ с сохранением знака малых изменений',()=>{
  assert.equal(millions(215086847461),'215\u00a0086,85');
  assert.equal(millions(1672271908,true),'+1\u00a0672,27');
  assert.equal(millions(-1700,true),'-0,002');
  assert.equal(millions(100,true),'< 0,001');
  assert.equal(millions(0,true),'0');
  assert.equal(millions(null),'—');
});

test('Для дельт поддержки и обеспеченности используется единая шкала с нейтральным нулём.', ()=>{
  for(const id of ['support_change','change:ksd:workers','service:library','provision:library']) {
    const change=id.includes('change');
    const layer={id,range:change?[-1,1]:[0,1],colors:['#a8071a','#ff7875','#f0f0f0','#73d13d','#237804']};
    const style=scenarioMapStyle(layer,change?'scenario':'delta');
    assert.deepEqual(style.range,[-1,1]);
    assert.deepEqual(style.stops,[-1,-.1,-.02,-.005,-.001,-1e-12,0,1e-12,.001,.005,.02,.1,1]);
    assert.equal(style.colors[6],'#f2f2f2');
    assert.equal(style.colors.length,style.stops.length);
    for(const direction of [-1,1]) {
      const ramp=style.colors.filter((_,i)=>Math.sign(style.stops[i])===direction);
      if(direction<0) ramp.reverse();
      const rgb=ramp.map(hex=>hex.slice(1).match(/../g).map(channel=>parseInt(channel,16)));
      rgb.forEach(([r,g,b],i)=>{
        assert.ok(direction<0 ? r>g && r>b : g>r && g>b);
        if(i) assert.ok(r+g+b < rgb[i-1].reduce((a,b)=>a+b));
      });
    }
  }
});

test('Шкала эффекта определяется паспортом. При округлении сохраняется знак',()=>{
  const signed=spatial_version=>hasSignedEffects({passport:{building_evaluation:{spatial_version}}});
  assert.equal(signed('spatial-effects-10'),true);
  assert.equal(signed('spatial-effects-11'),true);
  assert.equal(signed('spatial-effects-12'),true);
  assert.equal(signed('spatial-effects-13'),true);
  assert.equal(signed('spatial-effects-14'),true);
  assert.equal(signed('spatial-risks-9'),false);
  assert.equal(signed('spatial-support-8'),false);
  assert.deepEqual([-1,-.2,-.0009,-0,.0001,.001,.4,1,null].map(effectValue),
    ['−1','−0,2','> −0,001','0','< +0,001','+0,001','+0,4','+1','—']);
});

test('Эффективность кварталов использует обе половины шкалы без повторного вычитания', ()=>{
  const effect=scenarioMapStyle({id:'efficiency',range:[-1,1]},'scenario');
  assert.deepEqual(effect,scenarioMapStyle({id:'support_change',range:[-1,1]},'scenario'));
  assert.equal(effect.layer,'blocks');
  for(const id of ['environment','environment:noise','environment:insolation','environment:recreation']) {
    assert.deepEqual(scenarioMapStyle({id,range:[-1,1]},'scenario'),effect);
  }
});

test('Риск сохраняет нейтральный ноль и различимый цвет малой потери', ()=>{
  for(const id of ['social_damage','investment','risk:ksd:workers']) {
    const style=scenarioMapStyle({id,range:[0,1]},'scenario');
    const delta=scenarioMapStyle({id:'support_change',range:[-1,1]},'scenario');
    const effect=scenarioMapStyle({id,range:[-1,1]},'scenario');
    assert.deepEqual(effect,delta);
    assert.deepEqual(style.stops,[0,1e-12,.001,.005,.02,.1,1]);
    assert.deepEqual(style.colors,delta.colors.slice(0,style.stops.length).reverse());
  }
});

test('Изменения поддержки сохраняют направление даже при округлении.', ()=>{
  assert.deepEqual([.51,-.25,0,.0001,-.0001].map(supportDelta),
    ['+0,51','-0,25','0','↑ < 0,001','↓ < 0,001']);
});

test('Эффективность и риски показаны на шкале от нуля до единицы',()=>{
  assert.equal(criterionValue(.0029368),'0,003');
  assert.equal(criterionValue(.9970632),'0,997');
  assert.equal(criterionValue(.000001),'< 0,001');
  assert.equal(criterionValue(0),'0');
  assert.equal(criterionValue(.999755),'> 0,999');
  assert.equal(criterionValue(1),'1');
});

test('Кнопка слоя нужна только для изменений за границей проекта, видимых на карте.', ()=>{
  const geometry = (...ids)=>({features:ids.map(id=>({properties:{id}}))});
  const result = {
    passport:{block_ids:['a','b']},
    blocks:geometry('a','b','c'),
    land_blocks:geometry('a','b','d'),
    block_layers:{
      area:{a:{delta:1}, b:{delta:-1}},
      social:{a:{delta:1}, c:{delta:0}, d:{delta:2}},
      service:{c:{delta:null}},
      land_value:{d:{delta:-10}},
    },
  };
  assert.equal(hasExternalEffect(result,'area'),false);
  assert.equal(hasExternalEffect(result,'social'),false);
  assert.equal(hasExternalEffect(result,'service'),false);
  assert.equal(hasExternalEffect(result,'missing'),false);
  assert.equal(hasExternalEffect(result,'land_value'),true);
  result.block_layers.social.c.delta = 0.001;
  assert.equal(hasExternalEffect(result,'social'),true);
});

test('В рабочем списке только видимые входы критериев без дубликатов. Нули и пропуски сохраняются.', ()=>{
  const rows=cityIndicators({
    items:[
      {id:'hiddenByValue', visible:false},
      {id:'hiddenByRole', value:1},
      {id:'indicator:66', number:'7.6', value:null},
      {id:'indicator:67', number:'7.6', value:0},
    ],
    assessment:[
      {id:'hiddenByValue', dependencies:[]},
      {id:'hiddenByRole', visible:false, dependencies:[{}]},
      {id:'indicator:66', dependencies:[{},{}]},
      {id:'indicator:67', dependencies:[]},
    ],
    derived:[
      {id:'fsi', value:0, dependencies:[{}]},
      {id:'fsi', value:0, dependencies:[{}]},
      {id:'mean_storeys', dependencies:[]},
    ],
  });
  assert.deepEqual(rows.map(row=>row.id), ['indicator:66','fsi']);
  assert.equal(rows[0].value, null);
  assert.equal(rows[1].value, 0);
});

test('В городе скрыты измерения без связей и входы, требующие проекта.', ()=>{
  const project=['construction','demolition','expected_damage','reference_damage'];
  const rows=cityIndicators({
    items:[{id:'statistic',status:'not_applicable',value:null,dependencies:[]}],
    derived:[
      ...project.map(id=>({id,status:'not_applicable',value:null})),
      {id:'fsi',status:'ready',value:0,dependencies:[{}]},
      {id:'mxi',status:'missing_input',dependencies:[{}],value:null,reason:'Нет жилой площади.'},
    ],
    assessment:[{id:'demolition',visible:true,dependencies:[{}]}],
  });
  assert.deepEqual(rows.map(row=>row.id),['fsi','mxi']);
  assert.equal(rows[1].reason,'Нет жилой площади.');
  const scenario={indicators:project.map(id=>({id,status:'not_applicable',visible:true,
    is_pilot:id.endsWith('damage'),baseline:0,scenario:100,delta:100})),layers:[]};
  for (const state of ['baseline','scenario','delta']) {
    const values=scenarioIndicators(scenario,{items:[]},state);
    assert.equal(values.length,4);
    assert.deepEqual(values.filter(item=>indicatorBasisLabel(item)==='Пилотная оценка').map(item=>item.id),
      ['expected_damage','reference_damage']);
  }
});

test('Для расчётных показателей доступны основания без общих оценочных меток.', ()=>{
  const item={value:0,is_estimated:true,is_test_method:true};
  assert.equal(indicatorBasisLabel(item),undefined);
  assert.equal(indicatorBasisLabel({...item,details:{basis:'Пятна зданий'}}),undefined);
  assert.equal(indicatorBasisLabel({...item,details:{components:[{value:.3}]}}),undefined);
  assert.equal(indicatorBasisLabel({...item,details:{origin:'published'}}),'Статистика');
});

test('Подробнее открывает дополнительные данные, без повторения видимого сравнения.', ()=>{
  const row = {baseline:100,scenario:80,normalization:{type:'share'},method:'Описание расчёта',
    comparable:{baseline:100,scenario:80},coverage:{comparable:2,total:2}};
  assert.equal(hasDetails(row),false);
  assert.equal(hasDetails({...row,coverage:{comparable:1,total:2}}),true);
  assert.equal(hasDetails({contribution:0}),true);
  assert.equal(hasDetails({components:[row]}),true);
});

test('В деталях только фактические значения без методики и выводов. Ноль отличается от пропуска.', ()=>{
  const facts = criterionFacts({
    damage_estimate:{method:'Описание расчёта'}, normalization:{type:'share'}, reason:'Текст вывода',
    damage_parts:{project:0,neighbors:12.34},
  });
  assert.deepEqual(facts.map(row=>[row.label,row.children]), [
    ['Прирост нагрузки в проекте, усл. м²','0'],
    ['Прирост нагрузки у соседей, усл. м²','12,34'],
  ]);
  assert.deepEqual(criterionFacts({occupation:{new_m2:10,released_m2:null}}).map(row=>row.children), ['10']);
  const external = criterionFacts({damage_parts:{project:10},components:[{id:'expected_damage',unit:'руб.'}]});
  assert.equal(external[0].label,'Ущерб в проекте, руб.');
  assert.deepEqual(criterionFacts({}), []);
});

test('Паспорт определяет рабочий список для обоих состояний и разности.', ()=>{
  const fixture={
    indicators:[
      {id:'removed', visible:false},
      {id:'unused', visible:true, baseline:1,scenario:2,delta:1,dependencies:[{}]},
      {id:'fsi', layer_id:'fsi', baseline:0.2, scenario:0.4, delta:0.2, dependencies:[{}]},
      {id:'school', visible:true, baseline:0, scenario:0.4, delta:null, reason:'Разный состав'},
    ],
    layers:[{id:'fsi',range:[0,1]}],
    lineage:{indicators:{
      removed:{dependencies:[]},
      unused:{visible:true,dependencies:[]},
      school:{visible:true,dependencies:[{}]},
    }},
  };
  const city={items:[{id:'school',visible:false}]};
  for (const [state,value] of [['baseline',0.2],['scenario',0.4],['delta',0.2]]) {
    const rows=scenarioIndicators(fixture,city,state);
    assert.deepEqual(rows.map(row=>row.id), ['fsi','school']);
    assert.equal(rows[0].value,value);
    assert.deepEqual(rows[0].map.range,state==='delta' ? [-1,1] : [0,1]);
    if (state==='delta') assert.equal(rows[1].value,null);
  }
});

test('До и после видна разница менее одной тысячной квадратного километра.', ()=>{
  const row = {id:'green', baseline:0.001403469, scenario:0.001216397, delta:-0.000187072, precision:3};
  const result = {indicators:[row], layers:[]};
  const values = ['baseline','scenario','delta'].map(state=>
    indicatorValue(scenarioIndicators(result,{items:[]},state)[0]));
  assert.deepEqual(values, ['0,001','0,001','> −0,001']);
});

test('Баллы сохраняют различие между малым вкладом, нулём и отсутствием оценки', ()=>{
  assert.equal(scorePoints(0.8882759318205482), '88,83');
  assert.equal(scorePoints(0.000008001644), '< 0,01');
  assert.equal(scorePoints(0.000008001644, true), '0,001');
  assert.equal(scorePoints(0.0001), '0,01');
  assert.equal(scorePoints(0), '0');
  assert.equal(scorePoints(null), '—');
  assert.equal(scorePoints(undefined), '—');
});

test('Каскадный эффект учитывает только видимые изменения обеспеченности, в том числе составных услуг', ()=>{
  const result={indicators:[{layer_id:'nutrition',definition:{result_field:'provision_ratio'}}]};
  assert.equal(provisionCascade(result,'nutrition','scenario'),true);
  assert.equal(provisionCascade(result,'provision:post','delta'),true);
  assert.equal(provisionCascade(result,'provision:post','baseline'),false);
  assert.equal(provisionCascade(result,'fsi','scenario'),false);
  const blocks={features:['a','b','c','d','e'].map(id=>({properties:{id}}))};
  const data={a:{delta:0.0000001}, b:{delta:-0.6}, c:{delta:null}, d:{delta:0}, f:{delta:1}};
  assert.deepEqual(changedBlocks(blocks,data),{growth:1,decline:1});
});


test('Уровни обеспеченности доступны только для рассчитанных состояний', ()=>{
  const layer = {id:'provision:school',range:[0,1],building_services:{baseline:['school']}};
  assert.equal(scenarioMapStyle(layer,'baseline').layer,'buildings');
  assert.equal(scenarioMapStyle(layer,'baseline').overview_layer,'blocks');
  assert.equal(scenarioMapStyle(layer,'scenario').layer,'blocks');
  assert.equal(scenarioMapStyle(layer,'delta').provision_levels,false);
  layer.building_services.scenario=['school'];
  layer.building_delta=true;
  assert.equal(scenarioMapStyle(layer,'scenario').provision_levels,true);
  assert.equal(scenarioMapStyle(layer,'delta').provision_levels,true);
});


test('Единый список нумеруется по разделам, поиск не меняет номера и исходные данные', ()=>{
  const row=(id,number,name)=>({id,number,name,groups:[{number:number.split('.')[0],name:'Исходная группа'},{name:'Подгруппа'}]});
  const data=[row('a','9.1.10','Школы'),row('b','3.1','Население'),row('c','9.1.2','Детские сады'),row('d','','Этажность')];
  const grouping={'Город':['3','Исходная группа'],'Социальная инфраструктура':['9']};
  const list=query=>indicatorSections(data,grouping,query).map(section=>[section.name,section.rows.map(r=>[r.position,r.item.id])]);
  assert.deepEqual(list(),[['Город',[[1,'b'],[2,'d']]],['Социальная инфраструктура',[[3,'c'],[4,'a']]]]);
  assert.deepEqual(list('детск сад'),[['Социальная инфраструктура',[[3,'c']]]]);
  assert.deepEqual(list('4'),[['Социальная инфраструктура',[[4,'a']]]]);
  assert.deepEqual(list('бассейн'),[]);
  assert.deepEqual(data.map(i=>i.number),['9.1.10','3.1','9.1.2','']);
});

test('Профиль квартала показывает только свои входы и сохраняет нули при переключении состояний', ()=>{
  const result={block_ids:['a','b'], layers:[{id:'service:x',range:[0,1]}],
    lineage:{indicators:{old:{visible:true,dependencies:[{}]}}},
    indicators:[{id:'service:x',number:'',name:'Школа',unit:'б.р.',visible:true,layer_id:'service:x',
      groups:[{name:'Обеспеченность',number:''}], dependencies:[{criterion:'social_damage'}],
      baseline:.25,scenario:0,delta:-.25},{id:'service:y',number:'',dependencies:[{}],baseline:null,scenario:null,delta:null}]};
  const rows=state=>scenarioIndicators(result,{items:[]},state);
  assert.deepEqual(rows('scenario').map(row=>row.value),[0,null]);
  assert.equal(rows('delta')[0].value,-.25);
  assert.equal(provisionCascade(result,'provision:x','scenario'),false);
  assert.deepEqual(indicatorSections(rows('baseline'),{},'школа')[0].rows.map(row=>row.position),[1]);
});

test('До трёх знаков для карты, показателей, рисков и эффективности без лишних нулей',()=>{
  assert.equal(criterionValue(185), '185');
  assert.equal(criterionValue(1200), '1\u00a0200');
  assert.equal(criterionValue(.230), '0,23');
  assert.equal(criterionValue(99.770345596), '99,77');
  assert.equal(criterionValue(.00229654,4), '0,002');
  assert.equal(criterionValue(.00015873), '< 0,001');
  assert.equal(indicatorValue({value:.98153846,precision:9}), '0,982');
  assert.equal(number(.123456,6), '0,123');
});

test('В профиль попадают только его входы, повторяющиеся услуги не дублируются и ноль сохраняется',()=>{
  const node=id=>({id});
  const axis=(...ids)=>({children:[{children:ids.map(node)}]});
  const detail={
    groups:[{id:'parents',children:[axis('shop','shop','missing'),axis('library')]},
      {id:'workers',children:[axis('office'),axis('library')]}],
    indicators:['shop','library','office','missing','unrelated'].map(id=>({
      id,baseline:id==='missing'?null:0,scenario:null,
    })),
  };
  const names=(group,position)=>profileInputs(detail,group,position).map(i=>i.id);
  assert.deepEqual(names(''),['shop','library','office']);
  assert.deepEqual(names('parents'),['shop','library']);
  assert.deepEqual(names('parents',0),['shop']);
  assert.deepEqual(names('',1),['library']);
  assert.deepEqual(names('workers',0),['office']);
});

test('Городской каталог исключает сервисы вне модели, сохраняя показатели других типов',()=>{
  const service=id=>({id,details:{components:[{service:id}]}});
  const catalog={items:[service('shop'),service('unrelated'),{id:'population'}],profile_services:['shop']};
  assert.deepEqual(cityIndicators(catalog).map(row=>row.id),['shop','population']);
});

test('На карте изменений остаются только сопоставимые ненулевые значения до округления',()=>{
  const features=[0,null,undefined,NaN,1e-14,-0.00001,0.00001,1].map(value=>({properties:{value}}));
  const result=changedFeatures({type:'FeatureCollection',features});
  assert.deepEqual(result.features.map(f=>f.properties.value),[-0.00001,0.00001,1]);
  assert.equal(features.length,8);
});


test('Полосы сервиса используют общий масштаб спроса и долю покрытия каждого состояния',()=>{
  const service={baseline:1,scenario:260/710,local:{
    baseline:{demand:29,supplied:29},scenario:{demand:710,supplied:260}}};
  assert.deepEqual(serviceBar(service,'baseline'),{width:29/710*100,covered:100});
  assert.deepEqual(serviceBar(service,'scenario'),{width:100,covered:260/710*100});
  assert.deepEqual(serviceBar({baseline:0},'baseline'),{width:100,covered:0});
  assert.equal(serviceBar({scenario:null},'scenario'),null);
  const improvement={baseline:0,scenario:1,local:{
    baseline:{demand:0.8,supplied:0},scenario:{demand:0.4,supplied:0.4}}};
  assert.deepEqual(serviceBar(improvement,'scenario'),{width:50,covered:100});
});

test('Сервисы раскрываются только под выбранным направлением поддержки',()=>{
  const axis=(...ids)=>({children:ids.map(id=>({id}))});
  const detail={support:{},axes:[{},{}],
    groups:[{id:'parents',children:[axis('store','library','store','work'),axis('park')]},
            {id:'workers',children:[axis('library'),axis('park')]}],
    indicators:['store','work','library','park'].map(id=>({id,service:id!=='work'?id:null,
      baseline:0,scenario:0,delta:id==='library'?.1:0}))};
  const rows=(view,group='')=>supportRows(detail,group,view,['Доход','Траты']);
  assert.equal(rows('all')[0].name,'Общий профиль');
  assert.equal(rows('all','parents').length,3);
  assert.deepEqual(rows(0).map(r=>r.id),['overall','axis-0','library','store','axis-1']);
  assert.deepEqual(rows(0,'workers').map(r=>r.id),['overall','axis-0','library','axis-1']);
  assert.deepEqual(rows(1).map(r=>r.id),['overall','axis-0','axis-1','park']);
  assert.equal(rows('risk').length,3);
});

test('Изменение капитализации использует красно-зелёную шкалу в процентах',()=>{
  const land=scenarioMapStyle({id:'land_change_pct',range:[-100,100]},'scenario');
  const social=scenarioMapStyle({id:'support_change',range:[-1,1]},'scenario');
  assert.deepEqual(land.stops,social.stops.map(x=>100*x));
  assert.deepEqual(land.colors,social.colors);
});
