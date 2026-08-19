"""
Stage 1 — load the 3 raw CSVs and clean them:
  - drop fully-blank rows
  - detect + drop repeated header rows embedded mid-file
  - detect + fix column-shifted rows
  - normalize email / phone / city / name

Run standalone (`python clean.py`) to sanity check row counts before
matching logic is added in merge.py.
"""
import re
import pandas as pd

DATA_DIR = ".."  # csvs live one level up from task1_merge/

# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "gurugram": "Gurgaon",
    "gurgaon": "Gurgaon",
    "new delhi": "Delhi",
    "delhi": "Delhi",
    "delhi ncr": "Delhi",
    "noida": "Noida",
    "pune": "Pune",
}

EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def normalize_email(val):
    if val is None:
        return ""
    val = str(val).strip().lower()
    if val in ("", "nan", "none"):
        return ""
    return val


def normalize_phone(val):
    """Strip everything to digits, keep the last 10 (Indian numbers with
    +91 / 0 / 91 prefixes all collapse to the same 10-digit local number)."""
    if val is None:
        return ""
    digits = re.sub(r"\D", "", str(val))
    if len(digits) < 10:
        return ""
    return digits[-10:]


def normalize_city(val):
    if val is None:
        return ""
    val = re.sub(r"\s+", " ", str(val).strip())
    if val == "" or val.lower() == "nan":
        return ""
    key = val.lower()
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    return val.title()


def normalize_name(val):
    if val is None:
        return ""
    val = re.sub(r"\s+", " ", str(val).strip())
    if val == "" or val.lower() == "nan":
        return ""
    return val.title()


def row_is_blank(row, cols):
    return all(str(row.get(c, "")).strip() in ("", "nan", "None") for c in cols)


def row_is_repeated_header(row, header_cols):
    return [str(row.get(c, "")).strip() for c in header_cols] == list(header_cols)


# ---------------------------------------------------------------------------
# Source-specific loaders
# ---------------------------------------------------------------------------

def load_source1():
    """Naukri applicants: Full Name, Email, Phone, City, Experience (Years),
    Current CTC, Applied Date, Skills"""
    path = f"{DATA_DIR}/source1_naukri_applicants.csv"
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    raw_count = len(df)
    header_cols = list(df.columns)

    df = df[~df.apply(lambda r: row_is_blank(r, header_cols), axis=1)]
    df = df[~df.apply(lambda r: row_is_repeated_header(r, header_cols), axis=1)]

    df = df.rename(columns={
        "Full Name": "name",
        "Email": "email",
        "Phone": "phone",
        "City": "city",
    })
    df["source_name"] = "source1_naukri_applicants"
    df["norm_email"] = df["email"].map(normalize_email)
    df["norm_phone"] = df["phone"].map(normalize_phone)
    df["norm_city"] = df["city"].map(normalize_city)
    df["norm_name"] = df["name"].map(normalize_name)
    return df, raw_count


def load_source2():
    """Gig workers: email_id, worker_name, rate, location, status, skill_tags
    Known planted issue: at least one row has its columns rotated
    (skill_tags value shifted into the email_id slot)."""
    path = f"{DATA_DIR}/source2_gig_workers.csv"
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    raw_count = len(df)
    header_cols = list(df.columns)

    df = df[~df.apply(lambda r: row_is_blank(r, header_cols), axis=1)]
    df = df[~df.apply(lambda r: row_is_repeated_header(r, header_cols), axis=1)]

    # --- fix column-shifted rows -------------------------------------------------
    # If email_id doesn't contain '@' but some other column in the row does,
    # rotate the row's values so the '@' field lands back in the email_id slot.
    def fix_shift(row):
        if "@" in row["email_id"]:
            return row
        values = [row[c] for c in header_cols]
        at_positions = [i for i, v in enumerate(values) if "@" in v]
        if len(at_positions) != 1:
            return row  # can't confidently fix, leave as-is
        j = at_positions[0]
        rotated = values[j:] + values[:j]
        return pd.Series(dict(zip(header_cols, rotated)))

    shifted_mask = ~df["email_id"].str.contains("@", na=False)
    n_shifted = int(shifted_mask.sum())
    if n_shifted:
        df.loc[shifted_mask, header_cols] = df.loc[shifted_mask].apply(fix_shift, axis=1)[header_cols]

    df = df.rename(columns={
        "email_id": "email",
        "worker_name": "name",
        "location": "city",
    })
    df["source_name"] = "source2_gig_workers"
    df["norm_email"] = df["email"].map(normalize_email)
    df["norm_phone"] = ""  # source2 has no phone column at all
    df["norm_city"] = df["city"].map(normalize_city)
    df["norm_name"] = df["name"].map(normalize_name)
    df.attrs["n_shifted"] = n_shifted
    return df, raw_count


def load_source3():
    """CBNexus contacts: Name, Phone Number, City, Verified, Projects Completed
    Known planted issue: the header row is repeated mid-file."""
    path = f"{DATA_DIR}/source3_cbnexus_contacts.csv"
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    raw_count = len(df)
    header_cols = list(df.columns)

    df = df[~df.apply(lambda r: row_is_blank(r, header_cols), axis=1)]
    n_before_header_drop = len(df)
    df = df[~df.apply(lambda r: row_is_repeated_header(r, header_cols), axis=1)]
    n_repeated_headers = n_before_header_drop - len(df)

    df = df.rename(columns={
        "Name": "name",
        "Phone Number": "phone",
        "City": "city",
    })
    df["source_name"] = "source3_cbnexus_contacts"
    df["norm_email"] = ""  # source3 has no email column at all
    df["norm_phone"] = df["phone"].map(normalize_phone)
    df["norm_city"] = df["city"].map(normalize_city)
    df["norm_name"] = df["name"].map(normalize_name)
    df.attrs["n_repeated_headers"] = n_repeated_headers
    return df, raw_count


def load_all_clean():
    results = {}
    df1, raw1 = load_source1()
    df2, raw2 = load_source2()
    df3, raw3 = load_source3()
    results["source1_naukri_applicants"] = (df1, raw1)
    results["source2_gig_workers"] = (df2, raw2)
    results["source3_cbnexus_contacts"] = (df3, raw3)
    return results


if __name__ == "__main__":
    results = load_all_clean()
    print("=" * 60)
    print("STAGE 1 — LOAD + CLEAN")
    print("=" * 60)
    total_raw = 0
    total_clean = 0
    for name, (df, raw) in results.items():
        total_raw += raw
        total_clean += len(df)
        print(f"\n[{name}]")
        print(f"  raw rows          : {raw}")
        print(f"  after cleaning    : {len(df)}  (dropped {raw - len(df)})")
        if "n_shifted" in df.attrs:
            print(f"  column-shift fixes: {df.attrs['n_shifted']}")
        if "n_repeated_headers" in df.attrs:
            print(f"  repeated headers dropped: {df.attrs['n_repeated_headers']}")
        empty_email = (df["norm_email"] == "").sum()
        empty_phone = (df["norm_phone"] == "").sum()
        print(f"  rows w/o usable email: {empty_email}/{len(df)}")
        print(f"  rows w/o usable phone: {empty_phone}/{len(df)}")

    print(f"\nTOTAL raw rows across 3 files : {total_raw}")
    print(f"TOTAL rows after cleaning     : {total_clean}")
