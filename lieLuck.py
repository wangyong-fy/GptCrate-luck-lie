import argparse
import json
import os
import random
import string
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://mails.luckyous.com/api/v1/openapi/email/purchases"
ENV_FILE = ".env"

# 裂变配置：每个原始邮箱生成 4 个别名，只做 1 轮（不做链式裂变）
FISSION_COUNT_PER_EMAIL = 4
FISSION_ROUNDS = 1

retry = Retry(
    total=3,
    backoff_factor=1,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"],
)

session = requests.Session()
session.mount("https://", HTTPAdapter(max_retries=retry))


def _read_env_value(path, key):
    if not os.path.exists(path):
        return None

    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            current_key, value = line.split("=", 1)
            if current_key.strip() != key:
                continue
            value = value.strip()
            if "#" in value and not value.startswith(("'", '"')):
                value = value.split("#", 1)[0].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            return value or None
    return None


def _upsert_env_value(path, key, value):
    lines = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()

    updated = False
    for i, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        current_key = stripped.split("=", 1)[0].strip()
        if current_key == key:
            lines[i] = f"{key}={value}\n"
            updated = True
            break

    if not updated:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{key}={value}\n")

    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def _prompt_positive_int(prompt, default):
    while True:
        raw = input(f"{prompt} (默认 {default}): ").strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            print("请输入有效的数字")
            continue
        if value > 0:
            return value
        print("请输入大于 0 的数字")


def _resolve_api_key(cli_api_key):
    if cli_api_key:
        _upsert_env_value(ENV_FILE, "LUCKMAIL_API_KEY", cli_api_key)
        return cli_api_key

    existing = _read_env_value(ENV_FILE, "LUCKMAIL_API_KEY")
    if existing and not existing.startswith("你的"):
        print("✅ 检测到 .env 中已有 LUCKMAIL_API_KEY，直接使用")
        return existing

    while True:
        api_key = input("请输入 LuckMail X-API-Key: ").strip()
        if api_key:
            _upsert_env_value(ENV_FILE, "LUCKMAIL_API_KEY", api_key)
            return api_key
        print("X-API-Key 不能为空")


def _rand_suffix(length=6):
    return "".join(random.choices(string.ascii_lowercase, k=length))


def _split_email(email):
    if "@" not in email:
        return None, None
    local, domain = email.rsplit("@", 1)
    return local, domain


def fission_emails(pairs, rounds=FISSION_ROUNDS, count_per_email=FISSION_COUNT_PER_EMAIL):
    """
    基于“查询到的原始邮箱（倒序）”裂变：
    1) 先保留原始顺序（后续仅用于去重）
    2) 按原始邮箱倒序处理（从最后一个开始）
    3) 仅做 rounds 轮裂变（默认 1 轮），且别名不参与下一次裂变
    """
    all_pairs = list(pairs)
    seen = {f"{e}---{t}" for e, t in pairs}

    # 仅原始 hotmail 且不含 '+' 的邮箱参与裂变，避免别名再次裂变
    # 按查询结果倒序，从最后一个邮箱开始处理
    base_pairs = []
    for email, token in reversed(pairs):
        local, domain = _split_email(email)
        if not local or not domain:
            continue
        if domain.lower() != "hotmail.com":
            continue
        if "+" in local:
            continue
        base_pairs.append((email, token))

    for _ in range(rounds):
        layer_pairs = []
        for email, token in base_pairs:
            local, domain = _split_email(email)
            generated = 0
            attempts = 0
            max_attempts = count_per_email * 10
            while generated < count_per_email and attempts < max_attempts:
                attempts += 1
                new_email = f"{local}+{_rand_suffix()}@{domain}"
                key = f"{new_email}---{token}"
                if key in seen:
                    continue
                seen.add(key)
                layer_pairs.append((new_email, token))
                generated += 1
        all_pairs.extend(layer_pairs)

    return all_pairs

def main():
    parser = argparse.ArgumentParser(description="查询 LuckMail 已购邮箱并裂变生成本地池")
    parser.add_argument("--api-key", help="LuckMail X-API-Key")
    parser.add_argument("--page", type=int, help="查询分页，需大于 0")
    parser.add_argument("--size", type=int, help="分页大小，需大于 0")
    args = parser.parse_args()

    api_key = _resolve_api_key(args.api_key)
    page = args.page if args.page and args.page > 0 else _prompt_positive_int("请输入分页 page", 1)
    page_size = args.size if args.size and args.size > 0 else _prompt_positive_int("请输入分页 size", 1000)

    headers = {"X-API-Key": api_key}
    params = {
        "page": page,
        "page_size": page_size,
        "project_id": 2,
        "keyword": "hotmail",
        "user_disabled": 0,
    }

    try:
        # timeout=(connect_timeout, read_timeout)
        resp = session.get(BASE_URL, params=params, headers=headers, timeout=(10, 90))
        print("HTTP:", resp.status_code)
        print("Content-Type:", resp.headers.get("Content-Type"))

        resp.raise_for_status()
        try:
            data = resp.json()
            print(json.dumps(data, ensure_ascii=False, indent=2))

            items = data.get("data", {}).get("list", [])
            pairs = []
            for item in items:
                email = (item.get("email_address") or "").strip()
                token = (item.get("token") or "").strip()
                if email and token:
                    pairs.append((email, token))

            expanded_pairs = fission_emails(pairs)
            original_keys = {f"{email}---{token}" for email, token in pairs}
            lines = [
                f"{email}---{token}"
                for email, token in expanded_pairs
                if f"{email}---{token}" not in original_keys
            ]

            out_dir = os.path.join("luckEmail")
            os.makedirs(out_dir, exist_ok=True)
            out_file = os.path.join(out_dir, "email.txt")
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))

            print(
                f"原始 {len(pairs)} 条，写入裂变 {len(lines)} 条，"
                f"已写入: {os.path.abspath(out_file)}"
            )
        except ValueError:
            print(resp.text)
    except requests.exceptions.ReadTimeout:
        print("请求超时：服务端响应过慢（读取超时）。请稍后重试，或增大 read timeout。")
    except requests.exceptions.ConnectTimeout:
        print("连接超时：无法在限定时间内建立连接。")
    except requests.exceptions.RequestException as e:
        print(f"请求失败：{e}")


if __name__ == "__main__":
    main()
