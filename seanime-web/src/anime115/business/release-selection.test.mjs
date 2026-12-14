import assert from 'node:assert/strict';
import test from 'node:test';
import {filterGroups,keepVisibleSelection,releaseId,resourceInventoryState,selectedEpisodes,toggleGroupSelection} from './release-selection.js';

const resource=(id,resolution,version)=>({
  resourceHash:id.repeat(40),release:{resolution,version},
});
const groups=[
  {subgroupId:'7',resources:[resource('a','1080p','chs-ja'),resource('b','720p','chs-ja'),resource('c','1080p','cht')]},
  {subgroupId:'8',resources:[resource('d','1080p','chs-ja')]},
];

test('resource filters combine dimensions and allow multiple values in one dimension',()=>{
  const result=filterGroups(groups,{group_ids:['7'],resolutions:['1080p','720p'],versions:['chs-ja']});
  assert.deepEqual(result.map(group=>group.subgroupId),['7']);
  assert.deepEqual(result[0].resources.map(releaseId),['a'.repeat(40),'b'.repeat(40)]);
});

test('subtitle-only and resolution-only filters work independently',()=>{
  assert.equal(filterGroups(groups,{group_ids:[],resolutions:['1080p'],versions:[]})
    .flatMap(group=>group.resources).length,3);
  assert.equal(filterGroups(groups,{group_ids:[],resolutions:[],versions:['cht']})
    .flatMap(group=>group.resources).length,1);
});

test('codec, subtitle mode and quality filters are applied when present',()=>{
  const rows=[
    {...resource('e','1080p','chs-ja'),release:{resolution:'1080p',version:'chs-ja',codec:'h265',subtitle_mode:'external',quality_score:180}},
    {...resource('f','1080p','chs-ja'),release:{resolution:'1080p',version:'chs-ja',codec:'h264',subtitle_mode:'soft',quality_score:90}},
  ];
  const result=filterGroups([{subgroupId:'7',resources:rows}],{
    group_ids:[],resolutions:[],versions:[],codecs:['h265'],subtitle_modes:['external'],quality_min_score:100,
  });
  assert.deepEqual(result[0].resources.map(releaseId),['e'.repeat(40)]);
});

test('group select-all touches only its filtered resources and preserves other groups',()=>{
  const visible=filterGroups(groups,{group_ids:[],resolutions:['1080p'],versions:['chs-ja']});
  const selected=new Set(['d'.repeat(40)]);
  const both=toggleGroupSelection(selected,visible[0].resources);
  assert.deepEqual([...both],['d'.repeat(40),'a'.repeat(40)]);
  assert.deepEqual([...toggleGroupSelection(both,visible[0].resources)],['d'.repeat(40)]);
  assert.deepEqual([...selected],['d'.repeat(40)]);
});

test('group select-all deduplicates stable IDs and excludes invalid IDs',()=>{
  const rows=[resource('a','1080p','chs'),resource('a','1080p','chs'),{resourceHash:'invalid'}];
  assert.deepEqual([...toggleGroupSelection(new Set(),rows)],['a'.repeat(40)]);
  assert.equal(releaseId({resourceHash:'A'.repeat(40)}),'a'.repeat(40));
});

test('a changed filter preserves visible selection and cannot restore hidden choices',()=>{
  const rows=groups.flatMap(group=>group.resources);
  const all=toggleGroupSelection(new Set(),rows);
  const retained=keepVisibleSelection(all,rows.filter(row=>row.release.resolution==='1080p'));
  assert.equal(retained.size,3);
  assert.equal(keepVisibleSelection(retained,rows),retained);
  assert.deepEqual([...toggleGroupSelection(retained,rows.filter(row=>row.release.resolution==='1080p'))],[]);
});

test('overlapping releases count each episode once and separate each destination',()=>{
  const pack={release:{episodes:[2,3,4]}}, single={release:{episodes:[3]}};
  assert.equal(selectedEpisodes([pack,single,{release:{episodes:[]}}]),3);
  const inventory={owned:{cloud:[2,3],vps:[]},pending:{cloud:[],vps:[4]}};
  assert.equal(resourceInventoryState(pack,inventory,'cloud'),'partial');
  assert.equal(resourceInventoryState(pack,inventory,'vps'),'pending');
  assert.equal(resourceInventoryState(single,inventory,'strm'),'');
});

test('scoped inventory uses verified local episode numbers instead of raw release numbers',()=>{
  const mapped={release:{episodes:[13,14]},inventory_episodes:[1,2]};
  const inventory={owned:{cloud:[1,2]},pending:{cloud:[]}};
  assert.equal(resourceInventoryState(mapped,inventory,'cloud'),'owned');
  assert.equal(selectedEpisodes([mapped]),2);
  assert.equal(resourceInventoryState({...mapped,inventory_episodes:[]},inventory,'cloud'),'');
});

test('manual pending applies only to matching BTIH in the selected destination',()=>{
  const hash='a'.repeat(40);
  const inventory={pending:{cloud:[1]},pending_hashes:{cloud:[hash],vps:[]}};
  const row={hash,inventory_episodes:[1]};
  assert.equal(resourceInventoryState(row,inventory,'cloud'),'pending');
  assert.equal(resourceInventoryState({...row,hash:'b'.repeat(40)},inventory,'cloud'),'');
  assert.equal(resourceInventoryState(row,inventory,'vps'),'');
});
