from email.utils import parsedate_to_datetime
import json
from http.client import HTTPException
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from .errors import ProviderError


BANGUMI_COOLDOWN = 'bangumi:public-cooldown:v1'


def retry_after_seconds(value, *, now=None, default=900, maximum=86400):
    if isinstance(value, str):
        value = value.strip()
        if value.isascii() and value.isdecimal():
            digits = value.lstrip('0')
            return maximum if len(digits) > 9 else max(1, min(maximum, int(digits or '0')))
        try:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is not None:
                delay = stamp.timestamp() - (time.time() if now is None else now)
                return max(1, min(maximum, int(delay) + 1))
        except (ValueError, OverflowError, OSError, TypeError):
            pass
    return min(default, maximum)


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (old.scheme,old.netloc) != (new.scheme,new.netloc):
            raise ProviderError('UPSTREAM_REDIRECT','上游返回了跨站重定向，已停止发送凭据')
        return super().redirect_request(req,fp,code,msg,headers,newurl)


class HTTP:
    """No logging of URLs, request bodies, credentials or provider responses."""
    def __init__(self,timeout=20,*,use_environment_proxy=True):
        self.timeout=timeout
        handlers=[SameOriginRedirect()]
        if not use_environment_proxy:handlers.append(urllib.request.ProxyHandler({}))
        self.opener=urllib.request.build_opener(*handlers)

    def open(self,method,url,*,body=None,form=None,headers=None):
        h={'User-Agent':'Mozilla/5.0 Mikan115/0.1','Accept':'application/json',**(headers or {})}
        payload=None
        if body is not None:
            payload=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
        if form is not None:
            payload=urllib.parse.urlencode(form,doseq=True).encode();h['Content-Type']='application/x-www-form-urlencoded'
        req=urllib.request.Request(url,data=payload,headers=h,method=method)
        try:
            return self.opener.open(req,timeout=self.timeout)
        except urllib.error.HTTPError as e:
            retry_after = e.headers.get('Retry-After') if e.code == 429 and e.headers else None
            e.close()
            error = ProviderError('UPSTREAM_HTTP_ERROR','上游请求失败，请检查连接状态',uncertain=method not in ('GET','HEAD'))
            error.provider_status = e.code
            if retry_after:
                error.retry_after = retry_after
            raise error from None
        except (TimeoutError,socket.timeout,urllib.error.URLError,ConnectionError,OSError):
            raise ProviderError('UPSTREAM_UNAVAILABLE','上游连接超时或暂时不可用',uncertain=method not in ('GET','HEAD'))

    def bytes(self,method,url,*,limit=8*1024*1024,**kwargs):
        try:
            with self.open(method,url,**kwargs) as response:
                expected=getattr(response,'length',None)
                raw=response.read(limit+1)
        except (HTTPException,OSError):
            raise ProviderError('UPSTREAM_UNAVAILABLE','上游连接中断或暂时不可用',
                                uncertain=method not in ('GET','HEAD')) from None
        if len(raw)>limit:raise ProviderError('UPSTREAM_TOO_LARGE','上游响应超过大小限制')
        if type(expected) is int and len(raw)<expected:
            raise ProviderError('UPSTREAM_UNAVAILABLE','上游响应不完整，请稍后重试',
                                uncertain=method not in ('GET','HEAD'))
        return raw

    def json(self,method,url,*,allow_list=False,**kwargs):
        try:
            data=json.loads(self.bytes(method,url,**kwargs))
        except (ValueError,UnicodeError):
            raise ProviderError('UPSTREAM_INVALID_JSON','上游返回数据格式异常',uncertain=method not in ('GET','HEAD'))
        if not isinstance(data,(dict,list)) or (isinstance(data,list) and not allow_list):
            raise ProviderError('UPSTREAM_INVALID_JSON','上游返回数据格式异常',uncertain=method not in ('GET','HEAD'))
        return data
