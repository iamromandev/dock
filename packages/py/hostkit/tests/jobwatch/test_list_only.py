"""list_jobs narrowed to some jobs: only their rows, only their peers asked."""

from hostkit.mesh import jobclient

from jobdata import make_job


def test_only_narrows_the_rows_and_the_peers_asked(rig, tmp_path, monkeypatch):
    # bug: a peer holding no watched job is still asked every round, or unwatched jobs show up (AC3)
    rig.host("bee")
    rig.host("cat")
    ids = [
        jobclient.send(rig.store, make_job(tmp_path, name=f"t{i}.mp4"), rig.peer(who), out_dir=tmp_path)
        for i, who in enumerate(("bee", "bee", "cat"))
    ]
    records = {f"{r.peer_name}-{r.n}": (r.peer_fp, r.n) for r in jobclient.Sent(rig.store).list()}
    asked = []
    real = jobclient._fetch_list
    monkeypatch.setattr(jobclient, "_fetch_list", lambda me, p, d: (asked.append(p.name), real(me, p, d))[1])
    rows = jobclient.list_jobs(rig.store, only={records[ids[0]], records[ids[1]]})
    assert sorted(r.id for r in rows) == sorted(ids[:2]) and asked == ["bee"]
    asked.clear()
    assert len(jobclient.list_jobs(rig.store)) == 3 and sorted(asked) == ["bee", "cat"]
