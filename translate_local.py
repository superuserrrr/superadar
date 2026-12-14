"""Translate articles in one process, writing a JSON record per complete article."""
import json
import re
import sys
import textwrap
from pathlib import Path

import ctranslate2
import sentencepiece

model = Path(sys.argv[1])
processor = sentencepiece.SentencePieceProcessor(model_file=str(model / "sentencepiece.model"))
translator = ctranslate2.Translator(str(model / "model"), device="cpu", inter_threads=1, intra_threads=1,
                                   compute_type="int8")


def translate(text):
    paragraphs = []
    for paragraph in text.splitlines():
        # Keep each inference bounded while preserving paragraph breaks.
        chunks = [
            chunk for sentence in re.split(r"(?<=[.!?])\s+", paragraph)
            for chunk in textwrap.wrap(sentence, width=350)
        ]
        if not chunks:
            paragraphs.append("")
            continue
        tokens = processor.encode(chunks, out_type=str)
        results = translator.translate_batch(tokens, beam_size=2, max_batch_size=16,
                                             max_input_length=300, max_decoding_length=300)
        paragraphs.append(" ".join(processor.decode(item.hypotheses[0]) for item in results))
    return "\n".join(paragraphs)


for article in json.load(sys.stdin):
    print(json.dumps([translate(text) for text in article]), flush=True)
