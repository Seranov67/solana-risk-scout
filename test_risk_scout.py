import datetime as dt
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
import risk_scout as rs

MINT='So11111111111111111111111111111111111111112'
POOL='HWwd82pM8UbLybbBMfCnBKJNikThREAF8nHTh9Jp9g8c'
OTHER='11111111111111111111111111111111'

def pool_payload(liquidity='100', pool=POOL, mint=MINT, name='pool'):
    return {'data': {'id':'solana_'+pool, 'attributes':{'address':pool,'name':name,'reserve_in_usd':liquidity,'volume_usd':{'h24':'25'}}, 'relationships':{'base_token':{'data':{'id':'solana_'+mint}},'quote_token':{'data':{'id':'solana_'+OTHER}}}}}

def cycle(value, second=0, mint=MINT, pool=POOL, cycle_id=None):
    stamp=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=second)).isoformat()
    market=rs.parse_pool(pool_payload(value,pool,mint),mint,pool)
    return {'cycle_id':cycle_id or str(second), 'network':rs.NETWORK,'mint':mint,'pool':pool,'market':{'url':'https://pro-api.coingecko.com/api/v3/onchain/networks/solana/pools/'+pool,'started_at':stamp,'fetched_at':stamp,'status':'ok','value':market},'chain':{'url':rs.RPC,'fetched_at':stamp,'value':{'status':'ok','slot':1}},'completed_at':stamp}

class RiskScoutTests(unittest.TestCase):
    def test_exact_pin_and_token(self):
        self.assertEqual(rs.parse_pool(pool_payload(),MINT,POOL)['status'],'ok')
        self.assertEqual(rs.parse_pool(pool_payload(pool=OTHER),MINT,POOL)['status'],'unknown')
        self.assertEqual(rs.parse_pool(pool_payload(mint=OTHER),MINT,POOL)['status'],'unknown')
        self.assertEqual(rs.parse_pool({'data':[]},MINT,POOL)['status'],'unknown')
    def test_null_zero_negative(self):
        self.assertEqual(rs.parse_pool(pool_payload('0'),MINT,POOL)['liquidity_usd'],'0')
        self.assertEqual(rs.parse_pool(pool_payload(None),MINT,POOL)['status'],'partial')
        self.assertEqual(rs.parse_pool(pool_payload('-1'),MINT,POOL)['status'],'partial')
        self.assertIsNone(rs.numeric('1e-999999999'))
    def test_threshold_and_recovery(self):
        a=cycle('100',-60,'So11111111111111111111111111111111111111112',POOL,'a')
        b=cycle('80.004',0,cycle_id='b')
        self.assertIsNone(rs.evaluate(a,b,Decimal(20),200)[1])
        b=cycle('80',0,cycle_id='b'); self.assertEqual(rs.evaluate(a,b,Decimal(20),200)[1]['type'],'liquidity_drop')
        zero=cycle('0',-1,cycle_id='zero'); self.assertEqual(rs.evaluate(a,zero,Decimal(20),200)[1]['delta_pct_exact'],'-100')
        self.assertIsNone(rs.evaluate(zero,cycle('0',0,cycle_id='zero2'),Decimal(20),200)[1])
        self.assertEqual(rs.evaluate(zero,cycle('50',0,cycle_id='recover'),Decimal(20),200)[1]['type'],'zero_recovery')
    def test_gap_future_identity(self):
        old=cycle('100',-1000,cycle_id='old'); cur=cycle('20',0,cycle_id='cur')
        self.assertEqual(rs.evaluate(old,cur,Decimal(20),200)[0]['reason'],'time gap or clock skew')
        old=cycle('100',-1,cycle_id='old'); cur['network']='other'
        self.assertEqual(rs.evaluate(old,cur,Decimal(20),200)[0]['reason'],'identity mismatch')
    def test_db_restart_zero_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'x.db'); store=rs.Store(path)
            a=cycle('100',-60,cycle_id='a'); store.process(a,20,150)
            z=cycle('0',-1,cycle_id='z'); cmp,ev=rs.evaluate(a,z,Decimal(20),150); store.process(z,20,150)
            store.close(); store=rs.Store(path)
            self.assertEqual(store.last_valid(MINT,POOL)['market']['value']['liquidity_usd'],'0')
            self.assertEqual(len(store.history(MINT,POOL)),2)
            self.assertEqual(store.db.execute('select count(*) from events').fetchone()[0],1)
            store.close()
    def test_html_escapes_untrusted_data(self):
        row=cycle('100',0); row['market']['value']['name']='<script>alert(1)</script>'; row['comparison']={'reason':'<script>'}
        output=rs.html_report([row]); self.assertNotIn('<script>',output); self.assertIn('&lt;script&gt;',output)
    def test_no_key_or_wrong_data_in_output(self):
        row=cycle('100',0); row['comparison']={}; row['events']=[]
        html=rs.html_report([row]); self.assertNotIn('x-cg-pro-api-key',html)
    def test_exact_threshold_beyond_decimal_context(self):
        old=cycle('100',-1,cycle_id='a')
        near=cycle('80.000000000000000000000000000001',0,cycle_id='b')
        self.assertIsNone(rs.evaluate(old,near,Decimal(20),150)[1])

    def test_stale_and_long_gap_zero_recovery(self):
        old=cycle('100',-1,cycle_id='a'); current=cycle('1',0,cycle_id='b')
        old['market']['value']['upstream_freshness']='stale'
        self.assertIsNone(rs.evaluate(old,current,Decimal(20),150)[1])
        zero=cycle('0',-1000,cycle_id='z')
        self.assertEqual(rs.evaluate(zero,current,Decimal(20),150)[0]['reason'],'recovery_unverified')

    def test_output_never_overwrites_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'scout.db')
            store=rs.Store(path); store.close()
            self.assertEqual(rs.main(['report',MINT,'--pool',POOL,'--db',path,'--output',path]),4)
            db=rs.sqlite3.connect(path)
            self.assertEqual(db.execute('select count(*) from cycles').fetchone()[0],0)
            db.close()

    def test_partial_recovery_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=rs.Store(str(Path(tmp)/'x.db'))
            a=cycle('100',-60,cycle_id='a'); store.process(a,20,150)
            bad=cycle(None,-30,cycle_id='b'); store.process(bad,20,150)
            self.assertEqual(bad['aggregate_status'],'partial')
            self.assertEqual(bad['events'][0]['type'],'data_degraded')
            good=cycle('50',0,cycle_id='c'); store.process(good,20,150)
            self.assertEqual([e['type'] for e in good['events']],['liquidity_drop','data_restored'])
            replay=cycle('50',0,cycle_id='c'); store.process(replay,20,150)
            self.assertEqual(store.db.execute('select count(*) from cycles').fetchone()[0],3)
            self.assertEqual(store.db.execute('select count(*) from events').fetchone()[0],3)
            store.close()

    def test_http_429_bounded_retry_and_no_secret_in_error(self):
        import urllib.error
        err=urllib.error.HTTPError('https://api.coingecko.com',429,'rate',{'Retry-After':'0'},None)
        with patch.object(rs.urllib.request, 'build_opener') as factory, patch.object(rs.time,'sleep') as sleep:
            factory.return_value.open.side_effect=err
            result=rs.request('https://api.coingecko.com/api/v3/onchain/networks/solana/test',headers={'x-cg-demo-api-key':'secret-test-value'})
        self.assertEqual(result['error'],'HTTP 429')
        self.assertEqual(result['attempts'],2)
        self.assertEqual(sleep.call_count,1)
        self.assertNotIn('secret-test-value',json.dumps(result))

    def test_retry_after_long_or_invalid_never_retries_early(self):
        import urllib.error
        for header in ('120', 'invalid', 'NaN', 'Wed, 01 Jan 2100 00:00:00 GMT'):
            with self.subTest(header=header):
                err=urllib.error.HTTPError('https://api.coingecko.com',429,'rate',{'Retry-After':header},None)
                with patch.object(rs.urllib.request,'build_opener') as factory, patch.object(rs.time,'sleep') as sleep:
                    factory.return_value.open.side_effect=err
                    result=rs.request('https://api.coingecko.com/api/v3/onchain/networks/solana/test')
                self.assertEqual(result['attempts'],1)
                sleep.assert_not_called()

    def test_authorities_must_be_valid_addresses_or_null(self):
        owner='TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
        info={'mintAuthority':MINT,'freezeAuthority':None,'decimals':9,'supply':'0'}
        doc={'jsonrpc':'2.0','id':1,'result':{'context':{'slot':10},'value':{'owner':owner,'data':{'parsed':{'type':'mint','info':info}}}}}
        self.assertEqual(rs.parse_chain(doc)['status'],'ok')
        for invalid in (True, 42, {}, '', 'invalid'):
            with self.subTest(invalid=invalid):
                info['freezeAuthority']=invalid
                self.assertEqual(rs.parse_chain(doc)['status'],'unknown')

    def test_report_marks_missing_chain_fields_unknown(self):
        row=cycle('100',0)
        output=rs.html_report([row])
        self.assertIn('Mint authority present: unknown',output)
        self.assertIn('Freeze authority present: unknown',output)
        self.assertIn('Static export: this report does not update automatically',output)
        self.assertIn('CoinGecko 24h volume (USD): 25',output)

    def test_html_change_has_units_and_baseline(self):
        row=cycle('80',0)
        row['comparison']={'delta_pct_exact':'-25/2','baseline_cycle_id':'baseline-test','gap_seconds':60}
        output=rs.html_report([row])
        self.assertIn('-25/2% (exact rational percent; baseline cycle: baseline-test; gap: 60 s)',output)

    def test_monitor_stops_after_deferred_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            report=cycle('100',0,cycle_id='deferred')
            report['market'].update(status='error',error='HTTP 503',retry_deferred=True)
            report['market']['value']={'status':'error','reason':'HTTP 503'}
            with patch.object(rs,'collect',return_value=report) as collect, patch.object(rs.time,'sleep') as sleep:
                code=rs.main(['run',MINT,'--pool',POOL,'--db',str(Path(tmp)/'db'),'--count','2'])
            self.assertEqual(code,3)
            self.assertEqual(collect.call_count,1)
            sleep.assert_not_called()

    def test_blocks_untrusted_host_and_write_rpc(self):
        with patch.object(rs.urllib.request, 'build_opener') as factory:
            self.assertEqual(rs.request('https://evil.example/',headers={'x-cg-pro-api-key':'secret'})['attempts'],0)
            self.assertEqual(rs.request(rs.RPC,payload={'method':'sendTransaction'})['attempts'],0)
            factory.assert_not_called()

    def test_solana_custom_ca_preserves_verification(self):
        import io
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b'{"jsonrpc":"2.0","id":1,"result":{}}'
        context=rs.ssl.create_default_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode,rs.ssl.CERT_REQUIRED)
        with patch.object(rs.ssl,'create_default_context',return_value=context) as create, patch.object(rs.urllib.request,'build_opener') as builder:
            builder.return_value.open.return_value=Response()
            result=rs.request(rs.RPC,payload={'method':'getAccountInfo'},ca_file='bundle.pem')
        create.assert_called_once_with(cafile='bundle.pem')
        self.assertEqual(result['status'],'ok')
        self.assertEqual(rs.request('https://api.coingecko.com/api/v3/onchain/networks/solana/test',ca_file='bundle.pem')['attempts'],0)

    def test_source_mismatch(self):
        a=cycle('100',-1,cycle_id='a'); b=cycle('80',0,cycle_id='b')
        b['market']['url']='https://different.invalid/'
        self.assertEqual(rs.evaluate(a,b,Decimal(20),150)[0]['reason'],'source mismatch')

    def test_chain_validation(self):
        owner='TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
        doc={'jsonrpc':'2.0','id':1,'result':{'context':{'slot':10},'value':{'owner':owner,'data':{'parsed':{'type':'mint','info':{'mintAuthority':None,'freezeAuthority':None,'decimals':9,'supply':'0'}}}}}}
        self.assertEqual(rs.parse_chain(doc)['status'],'ok')
        doc['result']['context']['slot']=True
        self.assertEqual(rs.parse_chain(doc)['status'],'unknown')
        doc['result']['context']['slot']=10; doc['result']['value']['owner']='other'
        self.assertEqual(rs.parse_chain(doc)['status'],'unknown')

    def test_out_of_order_not_promoted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=rs.Store(str(Path(tmp)/'x.db'))
            a=cycle('100',-30,cycle_id='a'); store.process(a,20,150)
            c=cycle('60',-10,cycle_id='c'); store.process(c,20,150)
            b=cycle('80',-20,cycle_id='b'); store.process(b,20,150)
            self.assertEqual(b['integrity'],'invalid_time')
            d=cycle('60',0,cycle_id='d'); store.process(d,20,150)
            self.assertEqual(d['comparison']['baseline_cycle_id'],'c')
            self.assertFalse(any(x['type']=='liquidity_drop' for x in d['events']))
            store.close()

    def test_stale_quality_and_sidecar(self):
        r=cycle('100',0); r['market']['value']['upstream_freshness']='stale'
        self.assertEqual(rs.quality(r),'stale')
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'x.db'); store=rs.Store(path); store.close()
            self.assertEqual(rs.main(['report',MINT,'--pool',POOL,'--db',path,'--output',path+'-journal']),4)
            self.assertFalse(Path(path+'-journal').exists())

    def test_extreme_json_decimal_is_sanitized(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b'{"bad":1e99999999999999999999}'
        with patch.object(rs.urllib.request,'build_opener') as builder:
            builder.return_value.open.return_value=Response()
            result=rs.request('https://api.coingecko.com/api/v3/onchain/networks/solana/test')
        self.assertEqual(result['status'],'error')
        self.assertNotIn('bad',result['error'])

    def test_json_float_is_decimal(self):
        import io
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,n): return b'{"price": 80.000000000000000000000000000001}'
        with patch.object(rs.urllib.request,'build_opener') as builder:
            builder.return_value.open.return_value=Response()
            result=rs.request('https://api.coingecko.com/api/v3/onchain/networks/solana/test')
        self.assertEqual(str(result['body']['price']),'80.000000000000000000000000000001')

    def test_reject_wrong_addresses(self):
        with self.assertRaises(SystemExit): rs.main(['run',MINT,'--pool','zzzz'])

if __name__=='__main__': unittest.main()
