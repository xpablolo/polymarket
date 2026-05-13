"""Automatic read-only esports provider evaluation, odds collection, overlap diagnostics."""
from __future__ import annotations
import csv, json
from pathlib import Path
from typing import Any
import pandas as pd
from pm_sports.config import EffectiveConfig
from pm_sports.research.esports.esports_fair_value import build_esports_fair_value_rows, save_esports_fair_value_report
from pm_sports.research.esports.esports_matching import load_esports_aliases, match_esports_markets
from pm_sports.research.esports.esports_reports import copy_latest, markdown_table, safe_run_meta, utc_stamp, write_report_bundle
from pm_sports.research.esports.providers import PROVIDER_CLASSES
from pm_sports.research.esports.providers.base import NORMALIZED_ODDS_COLUMNS, dataclass_dict, provider_priority, sanitize_payload

def split_csv(value: str | list[str] | None, default: list[str] | None = None) -> list[str]:
    if value is None: return default or []
    if isinstance(value, list): return [str(x).strip() for x in value if str(x).strip()]
    return [p.strip() for p in str(value).split(',') if p.strip()]

def make_provider(name: str, config: EffectiveConfig):
    cls = PROVIDER_CLASSES.get(name.lower().strip())
    if not cls: raise ValueError(f"unsupported esports provider: {name}")
    return cls(config)

def evaluate_providers(*, providers: list[str], games: list[str], markets: list[str], mock_if_no_key: bool, config: EffectiveConfig) -> dict[str, Any]:
    rows=[]; raw={}
    for name in providers:
        p=make_provider(name, config); health=p.healthcheck(); disc=p.discover_supported_games(games=games, markets=markets, mock=mock_if_no_key)
        mode='real' if health.can_call_real_api else ('mock' if mock_if_no_key else 'none')
        df=pd.DataFrame(columns=NORMALIZED_ODDS_COLUMNS); events_rows=0
        if mode in {'mock','real'}:
            try:
                events=p.fetch_events(games=games, mode=mode); events_rows=len(events)
                if getattr(p,'odds_capable',True): df=p.normalize_odds(p.fetch_odds(games=games, markets=markets, mode=mode), provider_mode=mode)
            except Exception as exc: disc.warnings.append(f"FETCH_FAILED:{type(exc).__name__}:{exc}")
        subtypes=sorted(set(df['market_subtype'].dropna().astype(str))) if not df.empty and 'market_subtype' in df else []
        games_cov=sorted(set(df['game_key'].dropna().astype(str))) if not df.empty and 'game_key' in df else list(disc.games_supported)
        odds_rows=len(df); bookmakers=int(df['bookmaker_key'].nunique()) if odds_rows and 'bookmaker_key' in df else 0
        q=_normalization_quality(df); c=_complexity_score(p.name); score=_recommendation_score(health.can_call_real_api, odds_rows, bool(getattr(p,'odds_capable',True)), len(games_cov), len(subtypes), q, c)
        decision=_decision(health.can_call_real_api, p.has_credentials(), mock_if_no_key, odds_rows, getattr(p,'odds_capable',True))
        row={'provider':p.name,'provider_key_present':p.has_credentials(),'real_api_callable':health.can_call_real_api,'real_mode_available':disc.real_mode_available,'mock_mode_available':disc.mock_mode_available,'provider_mode_evaluated':mode,'health_status':health.status,'coverage_sufficient':disc.coverage_sufficient,'fair_value_ready':bool(health.can_call_real_api and odds_rows>0),'esports_games_covered':len(games_cov),'games_supported':','.join(disc.games_supported),'odds_rows':odds_rows,'events_rows':events_rows,'bookmaker_count':bookmakers,'market_subtypes_covered':','.join(subtypes),'overlap_with_pm_events':0,'overlap_with_pm_supported_subtypes':len(set(subtypes)&set(markets)),'normalization_quality':q,'integration_complexity':c,'recommendation_score':score,'decision':decision,'warnings':';'.join(disc.warnings)}
        rows.append(row); raw[p.name]={'health':dataclass_dict(health),'discovery':dataclass_dict(disc),'sample_rows':df.head(20).to_dict('records')}
    rows.sort(key=lambda r: float(r['recommendation_score']), reverse=True); best=rows[0] if rows else {}
    metrics={'providers':len(rows),'best_provider':best.get('provider',''),'best_decision':best.get('decision',''),'real_callable_count':sum(1 for r in rows if r['real_api_callable']),'mock_available_count':sum(1 for r in rows if r['mock_mode_available'])}
    md='\n'.join(['# Esports provider evaluation (research-only)',*[f"{k}: `{v}`" for k,v in metrics.items()],'','## Providers',markdown_table(rows,['provider','provider_key_present','real_api_callable','provider_mode_evaluated','odds_rows','events_rows','bookmaker_count','market_subtypes_covered','normalization_quality','recommendation_score','decision','warnings']),'','Safety: provider discovery/odds read-only; keys are not printed/saved; no trading/orders/wallet/auth Polymarket.'])
    paths=write_report_bundle(prefix='esports_provider_evaluation', rows=rows, markdown=md, raw_payload=sanitize_payload(raw), config=config, parameters={'providers':providers,'games':games,'markets':markets,'mock_if_no_key':mock_if_no_key,'source_endpoints':['provider read-only odds/events if configured','local mock fixtures']}, metrics=metrics)
    return {'rows':rows,'metrics':metrics,'paths':paths,'raw':raw}

def collect_esports_odds_auto(*, provider_name: str, games: list[str], markets: list[str], mock_if_no_key: bool, config: EffectiveConfig) -> dict[str, Any]:
    providers=provider_priority(config) if provider_name=='auto' else [provider_name]
    ev=evaluate_providers(providers=providers,games=games,markets=markets,mock_if_no_key=mock_if_no_key,config=config)
    chosen=_choose_provider(ev['rows'], allow_mock=mock_if_no_key, explicit=(None if provider_name=='auto' else provider_name))
    if chosen:
        p=make_provider(chosen['provider'], config); mode='real' if chosen.get('real_api_callable') else 'mock'; df=p.normalize_odds(p.fetch_odds(games=games,markets=markets,mode=mode),provider_mode=mode); chosen_name=chosen['provider']
    else:
        mode='none'; chosen_name='none'; df=pd.DataFrame(columns=NORMALIZED_ODDS_COLUMNS)
    data_dir=config.resolved_data_dir(); stamp=utc_stamp(); processed=data_dir/'processed'/'esports'; reports=data_dir/'reports'/'esports'; processed.mkdir(parents=True,exist_ok=True); reports.mkdir(parents=True,exist_ok=True)
    csv_path=processed/f'esports_odds_auto_{stamp}.csv'; latest=processed/'esports_odds_auto_latest.csv'; df.to_csv(csv_path,index=False); copy_latest(csv_path,latest)
    fair_ready=bool(mode=='real' and not df.empty and df.get('valid_market_group',pd.Series(dtype=bool)).astype(bool).any())
    metrics={'provider':chosen_name,'provider_mode':mode,'rows':len(df),'events':int(df['provider_event_id'].nunique()) if not df.empty else 0,'fair_value_real_ready':fair_ready,'mock_not_usable_for_real_fair_value':mode=='mock'}
    md='\n'.join(['# Esports odds auto collection (read-only)',*[f"{k}: `{v}`" for k,v in metrics.items()],'','Safety: odds collection only; mock rows are QA only; no trading/orders/wallet/auth Polymarket.'])
    md_path=reports/f'esports_odds_auto_{stamp}.md'; meta_path=reports/f'esports_odds_auto_{stamp}.meta.json'; md_path.write_text(md,encoding='utf-8')
    run_meta=safe_run_meta(config, command='collect-esports-odds-auto', parameters={'provider':provider_name,'games':games,'markets':markets,'mock_if_no_key':mock_if_no_key,'source_endpoints':['provider read-only odds/events if configured','local mock fixtures']}, metrics=metrics)
    meta_path.write_text(json.dumps({**run_meta,'paths':{'csv':str(csv_path),'latest_csv':str(latest),'md':str(md_path),'meta':str(meta_path)},'evaluation_paths':{k:str(v) for k,v in ev['paths'].items()}},indent=2,sort_keys=True,default=str),encoding='utf-8')
    return {'rows':df.to_dict('records'),'metrics':metrics,'paths':{'csv':csv_path,'latest_csv':latest,'md':md_path,'meta':meta_path},'evaluation':ev}

def provider_overlap(*, provider_odds_csv: str|Path, pm_esports_csv: str|Path, config: EffectiveConfig, allow_mock_fair_value_for_tests: bool=False) -> dict[str, Any]:
    odds=_read_csv_dicts(_resolve_latest_odds(provider_odds_csv,config)); pm=_read_csv_dicts(_resolve_latest_pm(pm_esports_csv,config)); mode=next((str(r.get('provider_mode') or '') for r in odds if r.get('provider_mode')),'')
    provider_events={str(r.get('provider_event_id')) for r in odds if r.get('provider_event_id')}; pm_supported=[m for m in pm if str(m.get('esports_supported_for_matching')).lower() in {'true','1','yes'} or str(m.get('market_subtype')) in {'series_winner','map_winner','total_maps','map_handicap'}]
    candidates=_simple_overlap_candidates(pm_supported,odds)
    metrics={'provider_events':len(provider_events),'pm_esports_markets':len(pm),'pm_clean_supported_markets':len(pm_supported),'matched_event_candidates':len(candidates),'high_confidence_like':sum(1 for c in candidates if c.get('confidence')=='high'),'game_title_overlap':len({c['game_title'] for c in candidates if c.get('game_title')}),'subtype_overlap':len({c['market_subtype'] for c in candidates if c.get('market_subtype')}),'team_alias_needed_count':0,'time_mismatch_count':0,'map_number_mismatch_count':0,'line_mismatch_count':0,'provider_only_events':max(0,len(provider_events)-len({c['provider_event_id'] for c in candidates})),'pm_only_events':max(0,len(pm_supported)-len(candidates)),'provider_mode':mode,'fair_value_allowed':bool(mode!='mock' or allow_mock_fair_value_for_tests)}
    md='\n'.join(['# Esports provider overlap diagnostics (read-only)',*[f"{k}: `{v}`" for k,v in metrics.items()],'','## Candidate sample',markdown_table(candidates[:40],['provider_event_id','pm_market_id','game_title','market_subtype','confidence']),'','Safety: diagnostics only; mock odds cannot produce real fair value unless explicit test flag is used.'])
    paths=write_report_bundle(prefix='esports_provider_overlap', rows=candidates, markdown=md, raw_payload=None, config=config, parameters={'provider_odds_csv':str(provider_odds_csv),'pm_esports_csv':str(pm_esports_csv),'allow_mock_fair_value_for_tests':allow_mock_fair_value_for_tests,'source_endpoints':[]}, metrics=metrics)
    return {'rows':candidates,'metrics':metrics,'paths':paths}

def esports_provider_lifecycle_auto(*, provider_name: str, games: list[str], markets: list[str], market_limit: int, orderbook_limit: int, mock_if_no_key: bool, config: EffectiveConfig) -> dict[str, Any]:
    from pm_sports.research.esports.esports_universe import collect_esports_markets_and_orderbooks
    odds=collect_esports_odds_auto(provider_name=provider_name,games=games,markets=markets,mock_if_no_key=mock_if_no_key,config=config); pm=collect_esports_markets_and_orderbooks(config=config, market_limit=market_limit, orderbook_limit=orderbook_limit)
    mode=odds['metrics']['provider_mode']; aliases=load_esports_aliases(); match_result=match_esports_markets(pm['markets'], odds['rows'], aliases=aliases)
    fv_rows,match_result=build_esports_fair_value_rows(pm['markets'],pm['orderbooks'],odds['rows'],config,match_result=match_result,aliases=aliases)
    if mode=='mock':
        for r in fv_rows:
            if r.get('paper_preview_action')=='WOULD_OPEN_BUY': r['paper_preview_action']='MOCK_WOULD_OPEN_BUY_QA_ONLY'
            r['fair_value_real_ready']=False
    fair=save_esports_fair_value_report(fv_rows,match_result,config,parameters={'provider':provider_name,'provider_mode':mode,'mock_if_no_key':mock_if_no_key})
    metrics={'provider':odds['metrics']['provider'],'provider_mode':mode,'fair_value_real_ready':bool(mode=='real' and fv_rows),'pm_esports_markets':len(pm['markets']),'provider_odds_rows':len(odds['rows']),'matches':len(match_result.get('matched',[])),'fair_value_rows':len(fv_rows),'would_open_buy_count_real':sum(1 for r in fv_rows if mode=='real' and r.get('paper_preview_action')=='WOULD_OPEN_BUY'),'would_open_buy_count_mock':sum(1 for r in fv_rows if mode=='mock' and 'WOULD_OPEN_BUY' in str(r.get('paper_preview_action'))),'warning':'MOCK_QA_ONLY_NO_REAL_OPPORTUNITIES' if mode=='mock' else ''}
    md='\n'.join(['# Esports provider lifecycle auto (research-only)',*[f"{k}: `{v}`" for k,v in metrics.items()],'',markdown_table(fv_rows[:30],['question','outcome','game_title','market_subtype','fair_prob','best_ask','paper_preview_action','rejection_reason']),'','Safety: no trading/orders/wallet/auth/user WS/signing/broker/paper execution.'])
    paths=write_report_bundle(prefix='esports_provider_lifecycle', rows=fv_rows[:100], markdown=md, raw_payload={'odds_paths':{k:str(v) for k,v in odds['paths'].items()},'pm_paths':{k:str(v) for k,v in pm['paths'].items()},'fair_value_paths':{k:str(v) for k,v in fair['paths'].items()}}, config=config, parameters={'provider':provider_name,'games':games,'markets':markets,'market_limit':market_limit,'orderbook_limit':orderbook_limit,'mock_if_no_key':mock_if_no_key,'source_endpoints':['provider read-only odds/events if configured','Polymarket public Gamma/CLOB read-only']}, metrics=metrics)
    return {'rows':fv_rows,'metrics':metrics,'paths':paths,'odds':odds,'pm':pm,'fair':fair}

def _normalization_quality(df: pd.DataFrame)->float:
    if df.empty: return 0.0
    req=['provider','provider_mode','provider_event_id','game_key','market_subtype','outcome','decimal_odds','external_group_id']; present=sum(1 for col in req if col in df.columns and df[col].notna().any()); valid=float(df.get('valid_market_group',pd.Series([False]*len(df))).astype(bool).mean()) if len(df) else 0.0
    return round((present/len(req)*0.7)+(valid*0.3),3)
def _complexity_score(provider: str)->float: return {'oddspapi':0.85,'opticodds':0.8,'pandascore':0.65,'abios':0.45}.get(provider,0.5)
def _recommendation_score(real: bool, odds_rows: int, odds_capable: bool, games: int, subtypes: int, quality: float, complexity: float)->float: return round((0.35 if real else 0.0)+(0.2 if odds_capable else 0.03)+min(0.15,odds_rows/100.0)+min(0.1,games*0.02)+min(0.1,subtypes*0.025)+quality*0.15+complexity*0.1,3)
def _decision(real: bool, key: bool, mock: bool, odds_rows: int, odds_capable: bool)->str:
    if real and odds_rows>0 and odds_capable: return 'READY_FOR_REAL_ODDS_TEST'
    if not key: return 'ONLY_MOCK_AVAILABLE' if mock else 'NEED_API_KEY'
    if not odds_capable: return 'READY_FOR_EVENT_METADATA_ONLY'
    if key and not real: return 'NEED_REAL_ENDPOINT_CONFIG'
    return 'NO_PROVIDER_READY'
def _choose_provider(rows:list[dict[str,Any]],*,allow_mock:bool,explicit:str|None=None)->dict[str,Any]|None:
    pool=[r for r in rows if explicit is None or r.get('provider')==explicit]; real=[r for r in pool if r.get('real_api_callable') and int(r.get('odds_rows') or 0)>0]
    if real: return sorted(real,key=lambda r:float(r['recommendation_score']),reverse=True)[0]
    if allow_mock:
        mock=[r for r in pool if r.get('mock_mode_available') and int(r.get('odds_rows') or 0)>0]
        if mock: return sorted(mock,key=lambda r:float(r['recommendation_score']),reverse=True)[0]
    return None
def _read_csv_dicts(path:Path)->list[dict[str,Any]]:
    if not path.exists(): return []
    with path.open(encoding='utf-8',newline='') as h: return list(csv.DictReader(h))
def _resolve_latest_odds(path:str|Path,config:EffectiveConfig)->Path: return config.resolved_data_dir()/'processed'/'esports'/'esports_odds_auto_latest.csv' if str(path)=='latest' else Path(path)
def _resolve_latest_pm(path:str|Path,config:EffectiveConfig)->Path:
    if str(path)=='latest':
        cs=[config.resolved_data_dir()/'processed'/'esports'/'esports'/'esports_markets_latest.csv', config.resolved_data_dir()/'processed'/'esports'/'esports_markets_latest.csv']; return next((p for p in cs if p.exists()), cs[0])
    return Path(path)
def _simple_overlap_candidates(pm_rows:list[dict[str,Any]], odds_rows:list[dict[str,Any]])->list[dict[str,Any]]:
    out=[]; seen=set()
    for pm in pm_rows:
        text=' '.join(str(pm.get(k) or '').lower() for k in ('question','slug','description'))
        for odd in odds_rows:
            if str(pm.get('game_title') or '') != str(odd.get('game_title') or odd.get('game_key') or ''): continue
            if str(pm.get('market_subtype') or '') != str(odd.get('market_subtype') or ''): continue
            teams=[str(odd.get('team_a') or odd.get('home_team') or '').lower(), str(odd.get('team_b') or odd.get('away_team') or '').lower()]; hits=sum(1 for t in teams if t and t in text)
            if hits>=1:
                key=(str(pm.get('market_id')),str(odd.get('provider_event_id')))
                if key not in seen: out.append({'pm_market_id':key[0],'provider_event_id':key[1],'game_title':pm.get('game_title',''),'market_subtype':pm.get('market_subtype',''),'confidence':'high' if hits==2 else 'medium'}); seen.add(key)
    return out
