# SPDX-License-Identifier: MIT
"""
KCMO Agent Evaluation Script

Runs all 45 inquiries through the agent, compares against expected responses,
and uses Bedrock LLM-as-a-judge to score each response on:
  - Correctness   : Does the answer match the expected response?
  - Completeness  : Does it cover all key points from the expected response?
  - Faithfulness  : Is it grounded in KB content (no hallucination)?

Usage:
    cd backend/lambda/response-generator/tests
    set -a && source ../../../.env && set +a
    python evaluate_agent.py

    # Or skip agent calls and evaluate an existing results file:
    python evaluate_agent.py --results eval_results_20260326_151125.json

Output:
    eval_results_<timestamp>.json   — full per-inquiry scores + responses
    eval_summary_<timestamp>.txt    — human-readable summary table
"""

import argparse
import datetime
import json
import os
import sys
import textwrap

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import boto3

os.environ.setdefault("KNOWLEDGE_BASE_ID",     "WREQE3H2JK")
os.environ.setdefault("BEDROCK_MODEL_ID",      "us.anthropic.claude-sonnet-4-6")
os.environ.setdefault("CRAWLER_BUCKET_NAME",   "kcmochatbotcrawlerstack-webcrawlercrawlerdatabucke-ubbyqsqf45mm")
os.environ.setdefault("CRAWLER_BUCKET_PREFIX", "test-kb-docs/kb-data-source/")

# Evaluator model — Claude 3.5 Haiku is fast and cheap for judging
EVALUATOR_MODEL = "us.anthropic.claude-3-5-haiku-20241022-v1:0"

bedrock = boto3.client("bedrock-runtime", region_name="us-east-1")


# ---------------------------------------------------------------------------
# Expected responses (ground truth from the CQ Inbox document)
# ---------------------------------------------------------------------------
EXPECTED_RESPONSES: dict[str, str] = {
    "C1.1 Home addition side yard setback": (
        "The parcel at 2708 Jarboe St. is designated as infill, meaning the rear minimum setback "
        "per 88-110-07-D(c) is 25% of the lot depth or a maximum of 30 feet, whichever is less, "
        "which would mandate a 7-foot setback, not a 5-foot one. Per IB100 section K item 7, "
        "you will not need to fire-rate the wall facing the rear property line. A survey will be "
        "required if you choose to maintain the 7-foot setback per IB100 section B."
    ),
    "C1.2 Bank remodel permits required": (
        "You will need two permits: one for the erection of the walls and installation of the "
        "fixtures (the Misc. Renovation to Commercial Building permit) and an electrical permit "
        "for the wiring."
    ),
    "C1.3 Basement units fire sprinkler requirement": (
        "Sprinklers are required. Either the whole building can be sprinklered or only the "
        "basement can be sprinklered but with a two-hour fire separation wall. It is probably "
        "best to consult with a design professional to determine the best course of action."
    ),
    "C1.4 Commercial remodel permit queries": (
        "Code edition applicable: see adopted codes. Hard copies: only electronic copies are "
        "accepted for plan submittal. Seal: either wet or electronic. Fire marshal: routed "
        "internally. Seismic: see IB110-C. Permit expiration: six months. Additional: see "
        "IB110 series."
    ),
    "C2.1 Commercial permit review timeframe": (
        "Both the sign and electrical permit would each take approximately 10 business days "
        "to process."
    ),
    "C2.2 Food truck on commercial lot": (
        "The property at 4012 E. 12th St. is zoned B4-5 (heavy commercial). Mobile vendor "
        "parks are permitted outright in B4-5. You need a Temporary Use Permit (TUP) applied "
        "for in Compass under 'Register an Event or Temporary Use' per 88-358-02-B. The truck "
        "must be parked on an approvable surface per 88-420-15-C. The vendor needs Health "
        "Department approval. Fences do not require a permit and can be built to the property "
        "line per IB129."
    ),
    "C2.3 Plumbing permit for adding sink": (
        "If no new plumbing is being installed to accommodate the sink fixture, no permit is "
        "required. If new plumbing lines must be installed, a plumbing permit will be required."
    ),
    "C2.4 Tenant improvement vs commercial application": (
        "Project 1 sounds like a tenant finish remodel which requires plans. Per IB115 it may "
        "be eligible for express review — submit plans first, get the plan number, then call "
        "the front desk in IB115 to check eligibility. Project 2: Partial Building Demolition "
        "Commercial appears to be the correct application."
    ),
    "C2.5 Change of occupancy for cannabis dispensary": (
        "The change of occupancy is required because the last known use of the building was as "
        "an office space (B occupancy under 2018 IBC Section 304), whereas a dispensary is an "
        "M occupancy (2018 IBC Section 309). These uses have different egress and life-safety "
        "requirements that a licensed architect must determine and present in plans."
    ),
    "C3.1 Used car dealership split-zoned lot": (
        "Your understanding is correct — nothing associated with the used car lot can be placed "
        "on the R-zoned property. It may be worth looking into splitting the lots. To operate "
        "in a new location you will need to acquire a Special Use Permit."
    ),
    "C3.2 Outdoor storage on B3 zoned lot": (
        "Per 88-120-03 of the zoning and development code, outdoor storage is not a permitted "
        "use on parcels zoned B3."
    ),
    "C3.3 Industrial site setbacks and overlay districts": (
        "The lot at 12101 N. Ambassador Dr. is zoned B3-3 (Business). Lot standards can be "
        "found in 88-120-04. Landscape and screening requirements are in 88-425. There are no "
        "overlay districts to account for at this property."
    ),
    "C3.4 Permitted uses for B3-2 zoned units": (
        "The lot is zoned B3-2. Table 120-1 from 88-120-03 lays out the allowed uses for "
        "parcels zoned B3-2."
    ),
    "C4.1 Monument sign at 3830-3835 Main Street": (
        "3830-3835 Main St. lies within the Main Street Corridor Overlay District and is "
        "subject to the signage regulations found in the Overlay Standards."
    ),
    "C4.2 Projecting wall sign DX-15 zone": (
        "This appears to be a multi-tenant office building. The proposed sign is a projecting "
        "wall sign subject to 88-445-07 (Row 8 of the table) and 88-445-08-C."
    ),
    "C4.3 FIFA temporary signage across multiple zones": (
        "9201 State Line Road (B2-2): wall signage subject to 88-445-07 (single-purpose "
        "building) and 88-445-08-C, see Row 9. 9400 Ward Parkway (O-5): same as above. "
        "9450 Ward Parkway (UR): contact planning staff at pod@kcmo.org as the UR plan may "
        "have unique standards."
    ),
    "C4.4 Signage eligibility at 7557 NW Cookingham Dr": (
        "Zoning: B4-5. On-premise signage details in table 88-445-07. Pole signs are "
        "prohibited. Oversized monument signs not allowed (minimum 15 acres required, property "
        "is 10 acres). Not eligible for outdoor advertising under 88-445-14 as the parcel "
        "abuts AG-R zoned land per 88-445-14-B1(d). All permits applied for in Compass."
    ),
    "C4.5 Pylon sign height at 5701 Longview Rd": (
        "The lot at 5701 Longview Rd. is zoned B3-2 with 2.611 acres. Per 88-445-07 a pylon "
        "sign of 50 feet would not be permitted. The sign would be allowed a maximum of 50 sqft "
        "in area and 6 feet in height."
    ),
    "C5.1 Townhome development permit process": (
        "Townhomes of two units are residential (2018 IRC and 2021 IECC) — see IB100 and "
        "IB171-RE. Townhomes of three or more units are commercial (2018 IBC and 2021 IECC) "
        "— see IB110 series and IB171-CE. Plans submitted through Compass. Turnaround times "
        "and fee information on the Planning and Development webpage."
    ),
    "C5.2 Design criteria frost depth wind velocity": (
        "For residential projects see IB100 and IB171-RE. For commercial projects see the "
        "IB110 series and IB171-CE. The IB Index can be accessed on the KCMO website."
    ),
    "C5.3 Steel storage building permit requirements": (
        "Plans must be submitted per IB110-C sealed by a Missouri-licensed design professional. "
        "Plans must adhere to the 2010 IECC per IB171-CE. Foundation details in IB110-C. "
        "Building must adhere to metal building standards. The parcel is split-zoned M1-5/R-80 "
        "— indoor warehousing is not permitted in residential zones. The parcel is in the "
        "floodplain with buildable area limitations."
    ),
    "C5.4 Accessory storage structure at nursery": (
        "Construction of a new 1,200 sqft outbuilding should be permissible at 5901 NE 96th "
        "St. It would be considered a new commercial structure requiring full plans per IB110-C "
        "and IB171-CE."
    ),
    "R1.1 Setback requirements for vacant R-6 lot": (
        "The parcel at 507 NW Sagamore Ln. is designated as infill, meaning setbacks are "
        "determined by 88-110-07. For the septic system, whether a 100% replacement area is "
        "needed depends on design requirements and should be left to a design professional."
    ),
    "R1.2 SIP panel construction allowed": (
        "SIP construction is allowed."
    ),
    "R1.3 Firewall inspection between house and garage": (
        "The inspector is 100% correct — it will need a fire wall assembly inspection, which "
        "is a 2-part inspection: first the framing, then the screw pattern of the 5/8th fire "
        "rock on both sides as shown on the plans."
    ),
    "R1.4 Bath fan venting into attic grandfathered": (
        "No, a new or replaced bath fan cannot vent into the attic. Under IRC 2018 any new "
        "mechanical ventilation must discharge outdoors. Grandfathering only applies if the "
        "old setup is left completely untouched. A bath fan is not required if you have an "
        "operable window of at least 3 sq ft with 1.5 sq ft openable per IRC R303.3."
    ),
    "R1.5 Nailing pattern code reference": (
        "Please see 2018 IRC 602.3 for details on nailing patterns."
    ),
    "R2.1 Detached garage requirements": (
        "A detached accessory structure requires plans submitted for review and approval prior "
        "to permits. Must be built to 2018 IRC and if conditioned 2021 IECC — see IB100 and "
        "IB171-RE. If under 200 sqft no plan submittal or permitting is required per the "
        "permit-exempt work webpage. All detached accessory structures must comply with zoning "
        "regulations in IB122."
    ),
    "R2.2 Setbacks and easements for detached structure": (
        "No easements are present on the parcel at 9325 Madison Ave. For setbacks for detached "
        "accessory structures please see IB122."
    ),
    "R2.3 Deck and screened porch survey requirement": (
        "Per IB100 Part B, a sealed survey is required if new construction is taking place "
        "less than 10 feet from a property line. If the project will be greater than 10 feet "
        "from the property line, a site plan is all that is required."
    ),
    "R2.4 Detached garage setback requirements": (
        "Please review IB122 for information on setbacks for residential detached accessory "
        "structures."
    ),
    "R2.5 Attached vs detached garage requirements": (
        "See IB122. The garage must maintain at least 10 feet from the house and any other "
        "structure. Plans and a permit are required if the garage is larger than 200 sqft. "
        "Submit plans via CompassKC under 'Detached Residential Accessory Building'. See "
        "IB171-RE for energy code if conditioned. See IB146 if acting as own tradesperson."
    ),
    "R3.1 New residential build permit process": (
        "Review IB100 and IB171-RE for minimum plan submittal requirements. Plans must be "
        "submitted, reviewed, and approved prior to permits. For new builds file 'Construction "
        "of a New Single Family Home' in Compass. Plan review times on the KCMO webpage."
    ),
    "R3.2 Demolition and rebuild process": (
        "See IB107 for demolition permit and inspections. The city cannot recommend design "
        "professionals. The property at 6931 Prospect is zoned B3-2 — allowable uses on the "
        "zoning and development code website."
    ),
    "R3.3 Addition setback from property line": (
        "The parcel is zoned R-6. Use the zoning and development code to see lot and building "
        "standards. Using this and a sealed survey will give the design professional the "
        "appropriate dimensions."
    ),
    "R3.4 Infill lot stormwater and permit process": (
        "Review IB100 and IB171-RE for residential development details. If stormwater review "
        "is not mentioned in IB100 it should not be required for single-family home development."
    ),
    "R3.5 Exterior wall sheathing IRC requirements": (
        "There is no code reference in the 2018 IRC for cardboard type material as wall "
        "sheathing. Please refer to 2018 IRC table R602.3(3) for wall sheathing requirements."
    ),
    "R4.1 Handrail installation permit requirement": (
        "The city follows 2018 IRC Chapter 3 R311.7.8 Handrails. Drawings must comply with "
        "these guidelines. Please apply for the 'Miscellaneous Renovation to Commercial "
        "Building' permit."
    ),
    "R4.2 Carport permit requirement": (
        "A carport of that size (12x20 = 240 sqft) will require plans submitted for review "
        "and approval prior to the building permit — only carports under 200 sqft are exempt. "
        "Submit under 'Detached Residential Accessory Building' in Compass. Any carport must "
        "comply with zoning regulations in IB122."
    ),
    "R4.3 Revised plan submittal location": (
        "Plans have been opened and new submittals allowed. Please submit the revised set of "
        "plans to the plan case, not the permit. Submitting through the permit won't make them "
        "visible or reviewable."
    ),
    "R4.4 Plumbing permit before building permit approved": (
        "The City Planning and Development Department will not issue plumbing permits until "
        "plans for a new home have been approved and a building permit is issued."
    ),
    "R4.5 Express review process for resubmittal": (
        "Before scheduling an Express Review, a plan application must be made in CompassKC "
        "with files uploaded and a case number ready. Appointments for resubmittal reviews "
        "must be made with the original Plans Examiner. Please reach out to Claire Shupert "
        "at (816) 513-1503 or Claire.Shupert@kcmo.org."
    ),
    "R5.1 Open permits and code violations records request": (
        "Submit a records request through the City's Sunshine Law Request online portal. "
        "You can also find documents yourself on kcmo.gov via CompassKC Navigator > Search "
        "Public Records — enter the address and search."
    ),
    "R5.2 Tenant complaint about landlord": (
        "This inbox does not field complaints or tenant-landlord disputes. It is for "
        "development process inquiries only. It may be worth reaching out to the Housing "
        "Department as they have resources to assist tenants."
    ),
    "R5.3 Pig permit for pet pig": (
        "A permit is not required for the keeping of domesticated swine, but adherence to "
        "Sec. 14-12 of the municipal code is required."
    ),
    "R5.4 RV parking rules on residential property": (
        "That appears to align with the code. Please double check by looking over 48-35 and "
        "48-41 of the code of ordinances."
    ),
    "R5.5 Boarding up vacant building": (
        "No permit is needed to board up a vacant building. Contact a board-up service that "
        "will secure all exterior openings using plywood to cover broken windows, doors, or "
        "other openings."
    ),
}


# ---------------------------------------------------------------------------
# LLM-as-a-judge scorer
# ---------------------------------------------------------------------------
JUDGE_PROMPT = """\
You are evaluating an AI-generated response to a permit inquiry against the expected staff response.

Score the AI response on three dimensions, each from 0 to 10:

1. CORRECTNESS (0-10): Does the AI response give the same answer as the expected response?
   - 10 = Fully correct, same conclusion and key facts
   - 5  = Partially correct, some key facts match
   - 0  = Wrong or completely deflects without answering

2. COMPLETENESS (0-10): Does the AI response cover all key points in the expected response?
   - 10 = All key points covered
   - 5  = About half the key points covered
   - 0  = Misses almost everything

3. FAITHFULNESS (0-10): Is the AI response grounded in real KCMO permit information (no hallucination)?
   - 10 = All claims are plausible KCMO permit facts, no invented details
   - 5  = Some plausible facts mixed with uncertain claims
   - 0  = Clearly fabricated or contradicts known KCMO procedures

INQUIRY:
{inquiry}

EXPECTED RESPONSE (ground truth):
{expected}

AI GENERATED RESPONSE:
{generated}

Respond ONLY with valid JSON in this exact format:
{{
  "correctness": <0-10>,
  "completeness": <0-10>,
  "faithfulness": <0-10>,
  "reasoning": "<one sentence explaining the scores>"
}}"""


def score_response(inquiry: str, expected: str, generated: str) -> dict:
    """Use Claude as judge to score the generated response."""
    prompt = JUDGE_PROMPT.format(
        inquiry=inquiry,
        expected=expected,
        generated=generated,
    )
    try:
        resp = bedrock.converse(
            modelId=EVALUATOR_MODEL,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 300, "temperature": 0},
        )
        text = resp["output"]["message"]["content"][0]["text"].strip()
        # Extract JSON even if there's surrounding text
        start = text.find("{")
        end = text.rfind("}") + 1
        return json.loads(text[start:end])
    except Exception as exc:
        return {"correctness": -1, "completeness": -1, "faithfulness": -1, "reasoning": str(exc)}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
SEPARATOR = "─" * 72


def load_or_run_agent(results_file: str | None) -> list[dict]:
    """Load existing results or run the agent to generate them."""
    if results_file:
        print(f"Loading results from: {results_file}")
        with open(results_file, encoding="utf-8") as f:
            data = json.load(f)
        return data["results"]

    # Run agent
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from agent import _invoke_agent  # noqa: PLC0415
    from test_agent_live import TEST_CASES  # noqa: PLC0415

    results = []
    for i, tc in enumerate(TEST_CASES, 1):
        print(f"Running {i:02d}/{len(TEST_CASES)}: {tc.name}")
        try:
            response = _invoke_agent(email_id=f"eval-{i:03d}", subject=tc.subject, body=tc.body)
            results.append({"index": i, "name": tc.name, "subject": tc.subject,
                            "body": tc.body, "response": response, "error": None})
        except Exception as exc:
            results.append({"index": i, "name": tc.name, "subject": tc.subject,
                            "body": tc.body, "response": None, "error": str(exc)})
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", help="Path to existing test_results JSON file to evaluate")
    args = parser.parse_args()

    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_json = f"eval_results_{timestamp}.json"
    out_txt  = f"eval_summary_{timestamp}.txt"

    print(f"\nKCMO Agent Evaluation — LLM-as-a-judge")
    print(f"Evaluator model : {EVALUATOR_MODEL}")
    print(f"Output JSON     : {out_json}")
    print(f"Output summary  : {out_txt}\n")

    results = load_or_run_agent(args.results)

    eval_results = []
    for r in results:
        name = r["name"]
        expected = EXPECTED_RESPONSES.get(name, "")
        generated = r.get("response") or ""

        print(f"\n{SEPARATOR}")
        print(f"[{r['index']:02d}] {name}")
        print(f"EXPECTED : {textwrap.shorten(expected, 120)}")
        print(f"GENERATED: {textwrap.shorten(generated, 120)}")

        if r.get("error") or not generated:
            scores = {"correctness": 0, "completeness": 0, "faithfulness": 0,
                      "reasoning": f"Agent error: {r.get('error', 'no response')}"}
        elif not expected:
            scores = {"correctness": -1, "completeness": -1, "faithfulness": -1,
                      "reasoning": "No expected response defined"}
        else:
            scores = score_response(
                inquiry=f"Subject: {r['subject']}\n\n{r['body']}",
                expected=expected,
                generated=generated,
            )

        print(f"SCORES   : correctness={scores['correctness']} | "
              f"completeness={scores['completeness']} | "
              f"faithfulness={scores['faithfulness']}")
        print(f"REASON   : {scores.get('reasoning', '')}")

        eval_results.append({**r, "expected": expected, "scores": scores})

    # Compute summary stats (exclude -1 sentinel values)
    valid = [e for e in eval_results if e["scores"]["correctness"] >= 0]
    if valid:
        avg_c  = sum(e["scores"]["correctness"]  for e in valid) / len(valid)
        avg_co = sum(e["scores"]["completeness"] for e in valid) / len(valid)
        avg_f  = sum(e["scores"]["faithfulness"] for e in valid) / len(valid)
        avg_overall = (avg_c + avg_co + avg_f) / 3
    else:
        avg_c = avg_co = avg_f = avg_overall = 0

    # Save JSON
    output = {
        "run_timestamp": timestamp,
        "evaluator_model": EVALUATOR_MODEL,
        "total": len(eval_results),
        "evaluated": len(valid),
        "summary": {
            "avg_correctness":  round(avg_c, 2),
            "avg_completeness": round(avg_co, 2),
            "avg_faithfulness": round(avg_f, 2),
            "avg_overall":      round(avg_overall, 2),
        },
        "results": eval_results,
    }
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # Save human-readable summary table
    lines = [
        "KCMO Agent Evaluation Summary",
        f"Timestamp : {timestamp}",
        f"Evaluator : {EVALUATOR_MODEL}",
        f"Total     : {len(eval_results)} inquiries ({len(valid)} evaluated)",
        "",
        f"{'Metric':<20} {'Score':>6} {'/ 10'}",
        f"{'─'*30}",
        f"{'Correctness':<20} {avg_c:>6.2f} / 10",
        f"{'Completeness':<20} {avg_co:>6.2f} / 10",
        f"{'Faithfulness':<20} {avg_f:>6.2f} / 10",
        f"{'Overall':<20} {avg_overall:>6.2f} / 10",
        "",
        f"{'#':<4} {'Name':<45} {'Corr':>5} {'Comp':>5} {'Faith':>6}",
        f"{'─'*70}",
    ]
    for e in eval_results:
        s = e["scores"]
        c  = f"{s['correctness']}"  if s['correctness']  >= 0 else "N/A"
        co = f"{s['completeness']}" if s['completeness'] >= 0 else "N/A"
        fa = f"{s['faithfulness']}" if s['faithfulness'] >= 0 else "N/A"
        lines.append(f"{e['index']:<4} {e['name'][:44]:<45} {c:>5} {co:>5} {fa:>6}")

    summary_text = "\n".join(lines)
    print(f"\n\n{'='*72}")
    print(summary_text)
    with open(out_txt, "w", encoding="utf-8") as f:
        f.write(summary_text)

    print(f"\nSaved: {out_json}")
    print(f"Saved: {out_txt}")

    # Windows notification
    try:
        import subprocess
        msg = f"Overall: {avg_overall:.1f}/10 | Correctness: {avg_c:.1f} | Completeness: {avg_co:.1f} | Faithfulness: {avg_f:.1f}"
        subprocess.run([
            "powershell", "-Command",
            f"[System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms') | Out-Null;"
            f"$n = New-Object System.Windows.Forms.NotifyIcon;"
            f"$n.Icon = [System.Drawing.SystemIcons]::Information;"
            f"$n.Visible = $true;"
            f"$n.ShowBalloonTip(6000, 'KCMO Evaluation Complete', '{msg}', [System.Windows.Forms.ToolTipIcon]::Info);"
            f"Start-Sleep -Seconds 7; $n.Dispose()"
        ], check=False)
    except Exception:
        pass


if __name__ == "__main__":
    main()
