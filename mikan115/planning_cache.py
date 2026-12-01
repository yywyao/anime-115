"""Short lived, bounded in-process snapshots for interactive read-only planning."""
from collections import OrderedDict
import threading
import time


class PlanningCache:
    def __init__(self, limit=72):
        self._entries=OrderedDict()
        self._inflight={}
        self._lock=threading.Lock()
        self.limit=limit

    def get(self,key,load,*,ttl,stale=0,refresh=False):
        """Return one result per key. A stale read can return while a bounded refresh runs."""
        while True:
            with self._lock:
                item=self._entries.get(key)
                pending=self._inflight.get(key)
                now=time.monotonic()
                if not refresh and item:
                    self._entries.move_to_end(key)
                    if now<item[0]:return item[2],'cached'
                    if now<item[1] and (pending or len(self._inflight)>=4):return item[2],'stale'
                if not pending:
                    if len(self._inflight)>=16:
                        break
                    pending=(threading.Event(),refresh);self._inflight[key]=pending
                    refresh_asynchronously=bool(not refresh and item and now<item[1])
                    if refresh_asynchronously:
                        threading.Thread(target=self._load,args=(key,load,ttl,stale,pending),kwargs={'silent':True},
                            name='planning-refresh',daemon=True).start()
                        return item[2],'stale'
                    return_after_load=True
                else:return_after_load=False
            if return_after_load:
                return self._load(key,load,ttl,stale,pending),'fresh'
            if not pending[0].wait(10):
                break
            if refresh and pending[1]:
                with self._lock:
                    updated=self._entries.get(key)
                    if updated is not None and updated is not item:return updated[2],'cached'
        return load(),'fresh'

    def discard(self,key):
        """Invalidate the value and any older write in progress for this key."""
        with self._lock:
            self._entries.pop(key,None)
            self._inflight.pop(key,None)

    def _load(self,key,load,ttl,stale,pending,*,silent=False):
        try:
            value=load()
            now=time.monotonic()
            with self._lock:
                if self._inflight.get(key) is pending:
                    self._entries[key]=(now+ttl,now+ttl+stale,value)
                    self._entries.move_to_end(key)
                    while len(self._entries)>self.limit:self._entries.popitem(last=False)
            return value
        except Exception:
            if not silent:raise
            with self._lock:
                current=self._entries.get(key)
                if current and self._inflight.get(key) is pending:
                    self._entries[key]=(time.monotonic()+5,current[1],current[2])
        finally:
            with self._lock:
                if self._inflight.get(key) is pending:self._inflight.pop(key,None)
            pending[0].set()
