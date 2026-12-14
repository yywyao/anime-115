import assert from 'node:assert/strict'
import {test} from 'node:test'
import {episodeNotice, episodePollInterval, resourceSearchOptions} from './resource-query.js'

const partial={preview_scope:'episode',preview_pending:true,preview_complete:false,items:[],preview_retry_after:2}
const query=(...pages)=>({state:{data:{pages}}})
test('incomplete episode pages never report an authoritative empty result',()=>{
    assert.match(episodeNotice(partial),/核对/)
    assert.match(episodeNotice({...partial,items:[{}]}),/部分/)
    assert.match(episodeNotice({...partial,preview_outcome:'fetch_failed',items:[{}]}),/保留/)
    assert.equal(episodeNotice({...partial,preview_complete:true,preview_outcome:'empty'}),'')
})
test('only the visible scoped first page polls, respecting retry delay',()=>{
    assert.equal(episodePollInterval(query({...partial,preview_retry_after:125})),125000)
    assert.equal(episodePollInterval(query({...partial,preview_complete:true})),false)
    assert.equal(episodePollInterval(query(partial,{})),false)
    assert.equal(episodePollInterval(query({...partial,preview_pending:false})),false)
    assert.equal(resourceSearchOptions({ident:'a',scope:{episode:1},group:'1'}).refetchInterval,false)
    assert.notDeepEqual(resourceSearchOptions({ident:'a',scope:{episode:1,season:2}}).queryKey,
                        resourceSearchOptions({ident:'a',scope:{episode:1,season:3}}).queryKey)
})
