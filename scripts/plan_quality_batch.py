"""Build explicit URL batches from previously captured link lists; no network."""
import json
from pathlib import Path
import sys

OUT = Path("data/quality-samples")


def links(sample):
    return json.loads((OUT / f"{sample}.json").read_text(encoding="utf-8"))["links"]


def save(name, urls):
    seen = set()
    rows = []
    for sample_id, url in urls:
        if url not in seen:
            seen.add(url)
            rows.append({"id": sample_id, "url": url})
    path = OUT / name
    path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(path, len(rows))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "3":
        rows = []
        for sample, name in [("yale-phil181-home", "yale-phil"), ("yale-psyc110-home", "yale-psych")]:
            rows += [(f"{name}-lecture-{i+1:02}", u) for i, u in enumerate([u for u in links(sample) if "/lecture-" in u][:6])]
        python = links("mit-python-home")
        chosen = [u for u in python if any(x in u for x in ("/pages/lecture-slides-code/", "/pages/assignments/", "/pages/syllabus/", "/pages/in-class-questions-and-video-solutions/lecture-1/"))]
        rows += [(f"mit-python-content-{i+1:02}", u) for i, u in enumerate(chosen[:4])]
        chosen = [u for u in links("mit-linear-home") if "/pages/" in u and any(x in u for x in ("/the-geometry-of-linear-equations/", "/elimination-with-matrices/", "/eigenvalues-and-eigenvectors/", "/singular-value-decomposition/"))]
        rows += [(f"mit-linear-content-{i+1:02}", u) for i, u in enumerate(chosen[:4])]
        save("batch-03.json", rows)
        raise SystemExit
    rows = [
        ("mit-python-home", "https://ocw.mit.edu/courses/6-0001-introduction-to-computer-science-and-programming-in-python-fall-2016/"),
        ("mit-linear-home", "https://ocw.mit.edu/courses/18-06sc-linear-algebra-fall-2011/"),
        ("yale-phil181-home", "https://oyc.yale.edu/philosophy/phil-181"),
        ("yale-psyc110-home", "https://oyc.yale.edu/introduction-psychology/psyc-110"),
        ("cmu-teaching-principles", "https://www.cmu.edu/teaching/principles/teaching.html"),
    ]
    see = links("stanford-see-cs229")
    rows += [(f"stanford-code-{i+1:02}", u) for i, u in enumerate([u for u in see if u.endswith(".txt")][:3])]
    rows += [(f"stanford-transcript-html-{i+1:02}", u) for i, u in enumerate([u for u in see if "/transcripts/" in u and u.endswith(".html")][:3])]
    rows += [(f"stanford-transcript-pdf-{i+1:02}", u) for i, u in enumerate([u for u in see if "/transcripts/" in u and u.endswith(".pdf")][:3])]
    rows += [(f"stanford-notes-pdf-{i+1:02}", u) for i, u in enumerate([u for u in see if "cs229-notes" in u and u.endswith(".pdf")][:4])]
    psych = [u for u in links("mit-psychology-home") if "/pages/" in u and any(x in u for x in ("introduction/", "brain-i", "memory-i"))]
    rows += [(f"mit-psych-lecture-{i+1:02}", u) for i, u in enumerate(psych[:3])]
    save("batch-02.json", rows)
