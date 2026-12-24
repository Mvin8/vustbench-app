import assert from 'node:assert/strict';
import test from 'node:test';
import { detailBounds, projectCenter } from '../src/environmentBounds.ts';

test('Детальный вид вписан в повёрнутую сетку с центром на участке',()=>{
  const project=[8,18,12,22];
  const corners=[[1,31],[21,29],[19,9],[-1,11]];
  const bounds=detailBounds(project,corners);
  assert.deepEqual(bounds,[1,11,19,29]);
  assert.deepEqual(projectCenter(bounds),[10,20]);
  assert.deepEqual(projectCenter(bounds),projectCenter(project));
});
