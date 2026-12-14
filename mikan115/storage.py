"""Selection and construction for the single active 115 storage adapter."""
from .errors import AppError
from .alist import Alist
from .openlist import OpenList

BACKENDS = {'alist': Alist, 'openlist': OpenList}


def selected_storage_backend(config, store):
    """Return the persisted backend, falling back to the deployment default."""
    selected = store.setting('storage_backend') or getattr(config, 'storage_backend', 'alist')
    if selected not in BACKENDS:
        return 'alist'
    return selected


def create_storage_backend(config, store, http=None, backend=None):
    """Build the selected adapter; both adapters expose the same workflow API."""
    backend = backend or selected_storage_backend(config, store)
    adapter = BACKENDS.get(backend)
    if adapter is None:
        raise AppError('INVALID_STORAGE_BACKEND', '请选择 AList 或 OpenList')
    return adapter(config, store, http=http)


def select_storage_backend(config, store, backend):
    """Persist a backend choice without probing or mutating either service."""
    if backend not in BACKENDS:
        raise AppError('INVALID_STORAGE_BACKEND', '请选择 AList 或 OpenList')
    store.set_setting('storage_backend', backend)
    return {'backend': backend}
