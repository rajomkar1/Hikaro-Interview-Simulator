import tempfile, wave, os, unittest
from stt.audio_input import WAVInput

class WAVInputTests(unittest.TestCase):
    def test_reads_timestamped_pcm_chunks_and_detects_end(self):
        with tempfile.TemporaryDirectory() as d:
            p=os.path.join(d,'candidate_test.wav')
            with wave.open(p,'wb') as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
                w.writeframes(b'\x00\x00'*1600)
            inp=WAVInput(p,chunk_ms=100,realtime=False)
            self.assertEqual(inp.speaker,'candidate'); self.assertEqual(inp.rate,8000)
            chunks=[inp.get_chunk(),inp.get_chunk(),inp.get_chunk()]
            self.assertEqual(chunks[0][0],0); self.assertEqual(chunks[1][0],100)
            self.assertIsNone(chunks[2]); self.assertTrue(inp.done)
            inp.close()

if __name__=='__main__': unittest.main()

class LiveQueueAdapterTests(unittest.TestCase):
    def test_preserves_capture_timestamp_and_bytes(self):
        import queue
        class Stream:
            speaker='candidate'; rate=16000; channels=1; live=queue.Queue()
        Stream.live.put((1234,b'pcm'))
        from stt.audio_input import LiveQueueInput
        inp=LiveQueueInput(Stream,downsample=False)
        self.assertEqual(inp.get_chunk(),(1234,b'pcm'))
    def test_downsamples_48k_stereo_to_16k_mono(self):
        import queue, numpy as np
        class Stream:
            speaker='interviewer'; rate=48000; channels=2; live=queue.Queue()
        stereo=np.repeat((np.sin(np.arange(4800)/10)*10000).astype(np.int16),2)   # 100 ms
        Stream.live.put((50,stereo.tobytes()))
        from stt.audio_input import LiveQueueInput
        inp=LiveQueueInput(Stream,downsample=True)
        self.assertEqual((inp.rate,inp.channels),(16000,1))
        ts,data=inp.get_chunk()
        self.assertEqual(ts,50); self.assertEqual(len(data),1600*2)               # 6x fewer bytes
