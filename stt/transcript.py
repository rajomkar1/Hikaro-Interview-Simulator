"""Stable utterance-level transcript events from Deepgram streaming segments."""
import json, uuid

class TranscriptProcessor:
    def __init__(self, speaker, log, callback=None):
        self.speaker, self.log, self.callback = speaker, log, callback
        self._current_id = None; self._sequence = 0; self._committed = []
        self._audio_origin_ms = None; self._utterance_start_ms = None
        self._confidences = []; self._speaker_words = {}
    def reset_connection(self):
        if self._committed or self._current_id:
            self.log.log("transcript_connection_reset", speaker=self.speaker, dropped_partial=" ".join(self._committed))
        self._current_id=None; self._committed=[]; self._utterance_start_ms=None; self._confidences=[]; self._speaker_words={}
    def set_audio_origin(self, timestamp_ms): self._audio_origin_ms = int(timestamp_ms)
    def process_message(self, raw):
        if isinstance(raw, bytes): raw = raw.decode("utf-8", errors="replace")
        try: msg=json.loads(raw)
        except (TypeError,json.JSONDecodeError): return None
        mtype=msg.get("type")
        if mtype in ("UtteranceEnd","SpeechStarted"):
            # Control signals (no text): tell the Listener exactly when speech starts / ends.
            marker={"speaker":self.speaker,"event":"utterance_end" if mtype=="UtteranceEnd" else "speech_started",
                    "timestamp_ms":self.log.now_ms(),"marker":True}
            if self.callback: self.callback(marker)
            self.log.log("transcript_marker",**marker)
            return marker
        if mtype not in ("Results","result"): return None
        alts=(msg.get("channel") or {}).get("alternatives") or []
        if not alts: return None
        segment=(alts[0].get("transcript") or "").strip()
        if not segment: return None
        is_segment_final=bool(msg.get("is_final")); speech_final=bool(msg.get("speech_final"))
        if self._current_id is None:
            self._sequence+=1; self._current_id=f"{self.speaker}-{self._sequence}-{uuid.uuid4().hex[:8]}"
        confidence=alts[0].get("confidence")
        if is_segment_final:
            self._committed.append(segment)
            if isinstance(confidence,(int,float)): self._confidences.append(float(confidence))
            for word in alts[0].get("words") or []:
                if isinstance(word,dict) and word.get("speaker") is not None:
                    self._speaker_words[word["speaker"]]=self._speaker_words.get(word["speaker"],0)+1
        combined=" ".join(self._committed + ([] if is_segment_final else [segment])).strip()
        final=speech_final
        start=msg.get("start")
        timestamp=self.log.now_ms()
        if self._audio_origin_ms is not None and isinstance(start,(int,float)):
            mapped=self._audio_origin_ms+int(float(start)*1000)
            if self._utterance_start_ms is None: self._utterance_start_ms=mapped
            timestamp=self._utterance_start_ms
        event={"speaker":self.speaker,"text":combined,"timestamp_ms":timestamp,"is_final":final,
               "provider_segment_final":is_segment_final,"speech_final":speech_final,
               "utterance_id":self._current_id,"sequence":self._sequence}
        confs=self._confidences if final else (self._confidences+([float(confidence)] if isinstance(confidence,(int,float)) else []))
        if confs: event["confidence"]=round(sum(confs)/len(confs),3)
        if self._speaker_words:
            # Diarized stream: label the utterance with its dominant voice (speaker_0, speaker_1, ...).
            event["speaker_label"]=f"speaker_{max(self._speaker_words,key=self._speaker_words.get)}"
        if self.callback: self.callback(event)
        self.log.log("transcript_update" if not final else "transcript_final", **event)
        if final: self._current_id=None; self._committed=[]; self._utterance_start_ms=None; self._confidences=[]; self._speaker_words={}
        return event
