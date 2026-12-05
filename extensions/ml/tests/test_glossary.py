from ml.glossary import CONCEPTS, FINDINGS, glossary
from runner.findings import CODES


def test_every_finding_code_has_a_meaning():
    assert set(FINDINGS) == set(CODES)


def test_concept_examples_name_real_codes():
    assert all(example is None or example in CODES for _, _, example in CONCEPTS.values())
    found = glossary()
    assert len(found["concepts"]) == len(CONCEPTS) and len(found["findings"]) == len(FINDINGS)


def test_the_chat_knows_every_concept_card():
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "web/src/generative.tsx").read_text()
    listed = re.search(r"export const CONCEPTS = \[(.*?)\] as const", source, re.S).group(1)
    assert re.findall(r'"([a-z_]+)"', listed) == list(CONCEPTS)
