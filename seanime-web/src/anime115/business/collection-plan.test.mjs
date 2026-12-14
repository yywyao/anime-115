import test from 'node:test';
import assert from 'node:assert/strict';
import {episodeRanges} from './collection-plan.js';
test('episode ranges preserve gaps and count each episode once',()=>{
 assert.equal(episodeRanges([42,1,2,2,3,41,9]),'1–3、9、41–42');assert.equal(episodeRanges([]),'');
});
