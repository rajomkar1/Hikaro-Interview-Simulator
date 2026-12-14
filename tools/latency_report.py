r"""Latency / efficiency report for a recorded practice session (works on encrypted logs too).

Usage:
  python tools\latency_report.py sessions\20261201_101500_ABCD-EFGH\events.jsonl.gz.enc [--json]

Per question it measures, on the session master clock:
  speech end  -> question committed   (STT + Listener classification)
  speech end  -> question ready       (the deliberate pause before showing)
  speech end  -> FIRST ANSWER WORD on the panel   <- the number the student feels
  answer source (prepared / predicted / cache / live) and whether a draft was kept
plus AI calls per question, prompt-cache read ratio, skipped acknowledgements, reconnects and the
project-plan target (first word < 2 s).
"""
import argparse, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TARGET_FIRST_WORD_MS = 2000


def load_events(path, sessions_dir=None):
    if path.endswith('.jsonl'):
        with open(path, encoding='utf-8') as f: return [json.loads(l) for l in f if l.strip()]
    from capture.session_log import read_session_log
    return read_session_log(path, sessions_dir)


def percentile(values, p):
    values = sorted(v for v in values if v is not None)
    if not values: return None
    k = (len(values) - 1) * p / 100.0; lo = int(k); hi = min(lo + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (k - lo))


def analyse(events):
    questions = {}; speech_ends = []; ai_calls = []; counters = {'acknowledgements_skipped': 0, 'reconnects': 0, 'listener_errors': 0,
                                                                  'drafts_kept': 0, 'predictions_prepared': 0, 'predictions_skipped': 0,
                                                                  'candidate_echo_dropped': 0}
    def q(qid): return questions.setdefault(qid, {'question_id': qid})
    for ev in events:
        etype = ev.get('type'); t = ev.get('t')
        if etype == 'listener_event':
            kind = ev.get('event'); qid = ev.get('question_id')
            if kind == 'interviewer_speech_end': speech_ends.append(ev.get('timestamp_ms', t))
            elif kind == 'acknowledgement_skipped': counters['acknowledgements_skipped'] += 1
            elif kind == 'listener_reconnecting': counters['reconnects'] += 1
            elif kind == 'listener_ai_error': counters['listener_errors'] += 1
            elif kind == 'candidate_echo_dropped': counters['candidate_echo_dropped'] += 1
            elif qid and kind in ('question_partial', 'question_committed', 'question_ready'):
                rec = q(qid)
                rec.setdefault('first_partial_ms' if kind == 'question_partial' else kind + '_ms', t)   # first time each stage is reached
                rec['text'] = ev.get('text') or rec.get('text')
                rec.setdefault('speech_type', (ev.get('classification') or {}).get('speech_type'))
        elif etype == 'answer_first_visible' and ev.get('question_id'):
            rec = q(ev['question_id']); rec.setdefault('first_visible_ms', t); rec.setdefault('source', ev.get('source')); rec.setdefault('draft', ev.get('draft'))
        elif etype == 'ready_answer_hit' and ev.get('question_id'):
            q(ev['question_id'])['ready_via'] = ev.get('via')
        elif etype == 'answer_draft_kept': counters['drafts_kept'] += 1
        elif etype == 'answer_predictions_prepared': counters['predictions_prepared'] += 1
        elif etype == 'answer_prediction_skipped': counters['predictions_skipped'] += 1
        elif etype == 'ai_call': ai_calls.append(ev)
    rows = []
    for rec in questions.values():
        ready = rec.get('question_ready_ms')
        if ready is None: continue
        ends = [e for e in speech_ends if e is not None and e <= ready + 50]
        end = ends[-1] if ends else None
        def delta(key): return None if end is None or rec.get(key) is None else max(0, rec[key] - end)
        rec.update({'speech_end_ms': end, 'commit_after_end': delta('question_committed_ms'), 'ready_after_end': delta('question_ready_ms'),
                    'first_word_after_end': delta('first_visible_ms')})
        rows.append(rec)
    cache_read = sum((c.get('cache_read_input_tokens') or (c.get('usage') or {}).get('cache_read_input_tokens') or 0) for c in ai_calls)
    cache_write = sum((c.get('cache_creation_input_tokens') or (c.get('usage') or {}).get('cache_creation_input_tokens') or 0) for c in ai_calls)
    uncached = sum((c.get('input_tokens') or (c.get('usage') or {}).get('input_tokens') or 0) for c in ai_calls)
    total_in = cache_read + cache_write + uncached
    first_words = [r['first_word_after_end'] for r in rows]
    sources = {}
    for r in rows: sources[r.get('source') or 'none'] = sources.get(r.get('source') or 'none', 0) + 1
    calls_by_kind = {}
    for c in ai_calls: calls_by_kind[c.get('kind', '?')] = calls_by_kind.get(c.get('kind', '?'), 0) + 1
    answer_ttft = [c.get('first_token_ms') for c in ai_calls if str(c.get('kind', '')).startswith('answer_full')]
    draft_ttft = [c.get('first_token_ms') for c in ai_calls if str(c.get('kind', '')).startswith('answer_draft')]
    measured = [v for v in first_words if v is not None]
    summary = {
        'questions_answered': len(rows),
        'first_word_after_speech_end_ms': {'p50': percentile(first_words, 50), 'p90': percentile(first_words, 90), 'max': max(measured) if measured else None},
        'ready_after_speech_end_ms': {'p50': percentile([r['ready_after_end'] for r in rows], 50), 'p90': percentile([r['ready_after_end'] for r in rows], 90)},
        'commit_after_speech_end_ms': {'p50': percentile([r['commit_after_end'] for r in rows], 50), 'p90': percentile([r['commit_after_end'] for r in rows], 90)},
        'answer_model_first_token_ms': {'p50': percentile(answer_ttft, 50), 'p90': percentile(answer_ttft, 90)},
        'draft_model_first_token_ms': {'p50': percentile(draft_ttft, 50), 'p90': percentile(draft_ttft, 90)},
        'answer_sources': sources,
        'ready_answer_rate': round(sum(v for k, v in sources.items() if k in ('prepared', 'predicted', 'cache')) / max(1, len(rows)), 3),
        'ai_calls': len(ai_calls), 'ai_calls_per_question': round(len(ai_calls) / max(1, len(rows)), 2), 'ai_calls_by_kind': calls_by_kind,
        'prompt_cache_read_ratio': round(cache_read / total_in, 3) if total_in else None,
        'target_first_word_ms': TARGET_FIRST_WORD_MS,
        'target_met_p90': (percentile(first_words, 90) or 10 ** 9) <= TARGET_FIRST_WORD_MS if measured else None,
        **counters}
    return summary, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('path'); ap.add_argument('--sessions-dir'); ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    summary, rows = analyse(load_events(args.path, args.sessions_dir))
    if args.json:
        print(json.dumps({'summary': summary, 'questions': rows}, indent=2, ensure_ascii=False)); return
    print('=== Latency summary ===')
    for k, v in summary.items(): print(f'{k:34s} {v}')
    print('\n=== Per question (ms after the interviewer stopped speaking) ===')
    print(f"{'commit':>7} {'ready':>7} {'1st word':>9}  source     question")
    for r in rows:
        print(f"{str(r.get('commit_after_end')):>7} {str(r.get('ready_after_end')):>7} {str(r.get('first_word_after_end')):>9}  {str(r.get('source')):10s} {(r.get('text') or '')[:70]}")


if __name__ == '__main__':
    main()
