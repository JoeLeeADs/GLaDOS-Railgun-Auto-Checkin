#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GLaDOS / Railgun 礼包码兑换（一次性手动工具）
==============================================
独立的兑换入口，不参与每日签到，也不改签到结果。

用法：仓库 Actions →「礼包码兑换」→ Run workflow
  · 兑换码          XXXXX-XXXXX-XXXXX-XXXXX（大小写、有无连字符都能自动规整）
  · 只兑换这个邮箱   目标账号邮箱，精确匹配（必须填；不会「全部账号都兑」）
  · 演练模式        yes = 只解析账号、不提交兑换请求

接口（与官网 /console/giftcard 页面完全一致）：
  POST https://<域名>/api/user/code
  Content-Type: application/json
  {"code": "XXXXX-XXXXX-XXXXX-XXXXX", "force": true}
  响应：{"code": 0, "message": "..."} → code == 0 视为兑换成功

安全设计：
  · 兑换码是**一次性消耗品**，故全程不自动重试；
  · 邮箱必须精确命中且唯一命中，命中 0 个或多于 1 个都直接中止；
  · 兑换前后各查一次状态与积分，结果（天数/积分变化）如实打印；
  · 任何异常只影响本工具退出码，不影响每日签到工作流。
"""
import json
import os
import re
import sys

import checkin as core

REDEEM_PATH = "/api/user/code"
CODE_PATTERN = re.compile(r"^[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}$")


def normalize_code(raw: str) -> str:
    """规整兑换码：只保留字母数字并转大写，20 位则按 5 位分组加连字符。"""
    compact = re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()
    if len(compact) == 20:
        return "-".join(compact[i:i + 5] for i in range(0, 20, 5))
    return (raw or "").strip().upper()


def parse_cookies() -> list:
    raw = os.getenv("COOKIES") or os.getenv("GLADOS_COOKIES") or ""
    return [c for c in (core.normalize_cookie(x) for x in re.split(r"\|\|\||[&\n]", raw)) if c]


def main() -> int:
    code = normalize_code(os.getenv("REDEEM_CODE", ""))
    target = (os.getenv("REDEEM_EMAIL", "") or "").strip().lower()
    dry_run = (os.getenv("DRY_RUN", "") or "").strip().lower() in ("1", "true", "yes", "on")

    if not CODE_PATTERN.match(code):
        core.logger.error("兑换码格式不对：%r（期望 XXXXX-XXXXX-XXXXX-XXXXX，共 20 位字母数字）", code)
        return 1
    if not target:
        core.logger.error("未指定目标邮箱（REDEEM_EMAIL），为避免误兑，已中止")
        return 1

    cookies = parse_cookies()
    if not cookies:
        core.logger.error("未检测到 COOKIES / GLADOS_COOKIES，无法定位账号")
        return 1

    domains = [d.strip() for d in (os.getenv("DOMAINS") or "").split(",") if d.strip()] or list(core.DEFAULT_DOMAINS)
    core.logger.info("礼包码 %s｜目标账号 %s｜模式 %s｜共 %d 个候选账号",
                     code, target, "演练（不提交）" if dry_run else "正式兑换", len(cookies))

    client = core.CheckinClient(domains, None, set())
    hit = []          # [(index, cookie, domain, email, left_days, points)]

    for idx, cookie in enumerate(cookies, 1):
        ok, err = core.validate_cookie(cookie)
        if not ok:
            core.logger.warning("账号 %d Cookie 格式异常，跳过：%s", idx, err)
            continue
        domain = client._resolve_domain(cookie)
        if not domain:
            core.logger.warning("账号 %d 所有候选域名均鉴权失败，跳过", idx)
            continue
        status = client._get_json(domain, core.STATUS_PATH, cookie) or {}
        data = status.get("data") or {}
        email = (data.get("email") or "").strip()
        left = core.safe_int_str(data.get("leftDays"))
        points = "-"
        p = client._get_json(domain, core.POINTS_PATH, cookie) or {}
        pts = p.get("points") if isinstance(p, dict) else None
        if pts is None and isinstance(p, dict):
            pts = (p.get("data") or {}).get("points")
        if pts is not None:
            points = core.safe_int_str(pts)
        core.logger.info("账号 %d｜%s｜%s｜剩余 %s 天｜%s 积分",
                         idx, core.mask_email(email or "unknown"), domain, left, points)
        if email.strip().lower() == target:
            hit.append((idx, cookie, domain, email, left, points))

    if not hit:
        core.logger.error("没有任何账号的邮箱等于 %s，已中止（未消耗兑换码）；"
                          "请对照上面的脱敏邮箱确认目标账号", target)
        return 1
    if len(hit) > 1:
        core.logger.error("有 %d 个账号命中 %s，无法判断该给谁，已中止（未消耗兑换码）", len(hit), target)
        return 1

    idx, cookie, domain, email, left_before, points_before = hit[0]
    core.logger.info("命中账号 %d（%s），当前剩余 %s 天 / %s 积分",
                     idx, core.mask_email(email), left_before, points_before)

    if dry_run:
        core.logger.info("演练模式：未提交兑换请求（兑换码未消耗）")
        return 0

    headers = client._headers(domain, cookie)
    headers["referer"] = f"https://{domain}/console/giftcard"
    try:
        resp = client.session.post(f"https://{domain}{REDEEM_PATH}",
                                   headers=headers,
                                   json={"code": code, "force": True},
                                   timeout=core.TIMEOUT)
    except Exception as e:  # noqa: BLE001
        # 兑换码一次性，网络异常不自动重试（避免「已成功但响应丢失」时白白浪费一次尝试）
        core.logger.error("兑换请求异常（不重试）：%s", e)
        return 1

    payload = core.safe_json(resp)
    core.logger.info("兑换接口返回：HTTP %d｜%s", resp.status_code, json.dumps(payload, ensure_ascii=False)[:500])
    if resp.status_code >= 400 or payload.get("code") != 0:
        core.logger.error("兑换失败：code=%s，message=%s", payload.get("code"), payload.get("message") or resp.text[:200])
        return 1

    # 兑换成功后复核天数与积分（只认接口复核结果，不只看那句「成功」）
    left_after, points_after = "-", "-"
    s2 = client._get_json(domain, core.STATUS_PATH, cookie) or {}
    d2 = s2.get("data") or {}
    if d2.get("leftDays") is not None:
        left_after = core.safe_int_str(d2["leftDays"])
    p2 = client._get_json(domain, core.POINTS_PATH, cookie) or {}
    pts2 = p2.get("points") if isinstance(p2, dict) else None
    if pts2 is None and isinstance(p2, dict):
        pts2 = (p2.get("data") or {}).get("points")
    if pts2 is not None:
        points_after = core.safe_int_str(pts2)

    core.logger.info("✅ 兑换成功｜账号 %d（%s）｜剩余 %s 天 → %s 天｜积分 %s → %s",
                     idx, core.mask_email(email), left_before, left_after, points_before, points_after)
    return 0


if __name__ == "__main__":
    sys.exit(main())
