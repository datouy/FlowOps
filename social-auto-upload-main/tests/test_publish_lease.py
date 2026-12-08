# -*- coding: utf-8 -*-
"""发布任务的租约归属：线程号后缀不能把"自己的任务"判成别人的。

回归用例。修之前 ``_run_job`` 直接比较 ``owner != EXECUTOR_ID``，而 worker
认领时写的是 ``{EXECUTOR_ID}-{worker_id}`` —— 两个值永远不相等，于是每个任务
被认领后立刻跳过：不展开子任务、状态卡在 running、租约过期再回收，循环往复。
"""
from __future__ import annotations

import publish_jobs


def test_worker_suffixed_owner_belongs_to_this_process():
    assert publish_jobs._owns_job(f"{publish_jobs.EXECUTOR_ID}-0")
    assert publish_jobs._owns_job(f"{publish_jobs.EXECUTOR_ID}-3")


def test_bare_executor_id_is_still_ours():
    """没有线程后缀（老版本 / 独立执行器直投）也要认。"""
    assert publish_jobs._owns_job(publish_jobs.EXECUTOR_ID)


def test_other_executor_is_not_ours():
    assert not publish_jobs._owns_job("worker-other-host-999-deadbeef-0")
    assert not publish_jobs._owns_job(f"{publish_jobs.EXECUTOR_ID}X-0")
    assert not publish_jobs._owns_job("")


def test_claim_token_carries_the_suffixed_identity():
    """认领时写进 executor_id 的值必须能被 _owns_job 认回来。"""
    identity = f"{publish_jobs.EXECUTOR_ID}-2"
    assert publish_jobs._owns_job(identity)
