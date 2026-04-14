# SPDX-License-Identifier: MIT
"""
Live integration test for the KCMO response generator agent.

Runs all 45 real-world permit inquiries against the Bedrock Knowledge Base,
prints each response to the console, and saves a full results JSON file for
side-by-side human review against expected responses.

Usage:
    cd backend/lambda/response-generator/tests
    set -a && source ../../../.env && set +a
    python test_agent_live.py

Results saved to: test_results_<timestamp>.json
"""

import datetime
import json
import os
import sys
import textwrap
from dataclasses import dataclass, asdict

os.environ.setdefault("KNOWLEDGE_BASE_ID",     "WREQE3H2JK")
os.environ.setdefault("BEDROCK_MODEL_ID",      "us.anthropic.claude-sonnet-4-6")
os.environ.setdefault("CRAWLER_BUCKET_NAME",   "kcmochatbotcrawlerstack-webcrawlercrawlerdatabucke-ubbyqsqf45mm")
os.environ.setdefault("CRAWLER_BUCKET_PREFIX", "test-kb-docs/kb-data-source/")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent import _invoke_agent  # noqa: E402


@dataclass
class TestCase:
    name: str
    subject: str
    body: str


TEST_CASES: list[TestCase] = [
    # ── C1: General Remodeling ──────────────────────────────────────────────
    TestCase(
        name="C1.1 Home addition side yard setback",
        subject="Home Addition",
        body="I'm having drawings made to add an addition to the south side of my home at 2708 Jarboe St. I had a survey done and the span from my house to the property line is 28 feet. I read in the eCode that the rules are a minimum side yard of 10% of the lot width, often with a maximum required setback of 8 feet from the interior property line. So, 10% is 2.8 feet. If I leave 5 feet, will that be acceptable?",
    ),
    TestCase(
        name="C1.2 Bank remodel permits required",
        subject="Bank remodel due diligence at 1837 Grand Blvd",
        body="I am working on collecting due diligence information for a potential minor remodel at an existing bank at 1837 Grand Blvd. The project will consist of removing existing freestanding furniture to install a millwork banking counter with full height walls and minor electrical work. Will we need to submit for plan review? What permits will need to be pulled?",
    ),
    TestCase(
        name="C1.3 Basement units fire sprinkler requirement",
        subject="1114 E Armour Blvd - fire sprinkler question for basement units",
        body="I'm under contract to purchase 1114 E Armour Blvd, a legal 9-unit building. I want to add two units in the basement (approx 3,000 SF, 10ft ceiling, large windows for egress). The building currently has fire extinguishers but no sprinklers. Would adding these 2 units require sprinklers for the new units and/or the rest of the building?",
    ),
    TestCase(
        name="C1.4 Commercial remodel permit queries",
        subject="2201 NW Barry Road - Building permit queries for Tractor Supply",
        body="This is with regards to a remodel commercial project at 2201 NW Barry Road for Tractor Supply Company. We would like to have the following information: code edition applicable, need for hard copy drawings, type of seal requirement, fire marshal review process, seismic design requirements, permit expiration, and any additional requirements.",
    ),
    # ── C2: Permits / Certificates of Occupancy ────────────────────────────
    TestCase(
        name="C2.1 Commercial permit review timeframe",
        subject="Walmart Paint & Sign Remodel - review timeframe",
        body="Is the review timeframe for the commercial permit or signage for the Walmart remodel project?",
    ),
    TestCase(
        name="C2.2 Food truck on commercial lot",
        subject="Mobile Vending at 4012 E 12th St",
        body="I want to place a food truck on part of my property at 4012 E. 12th St. The property is zoned B4-5. What do I need to do to operate a food truck there? What permits are required?",
    ),
    TestCase(
        name="C2.3 Plumbing permit for adding sink",
        subject="Plumbing Permit for Existing Bathroom - adding a sink",
        body="I am a new tenant opening an interior design studio in Brookside Plaza. There is an existing bathroom in the space without a sink. We would like to add a sink. Would a plumbing trade permit be sufficient, or are additional permits required?",
    ),
    TestCase(
        name="C2.4 Tenant improvement vs commercial application",
        subject="Type of permit application - 1300 Summit Street",
        body="I am working on a project at 1300 Summit Street. Project 1: Renovation to existing portion of building, no change of occupancy, adding office space and adult education spaces. Is this a full commercial building application or commercial express review? Project 2: Interior demolition including MEP and small portion of floor/structure for future stair. Is Partial Building Demolition - Commercial the correct application?",
    ),
    TestCase(
        name="C2.5 Change of occupancy for cannabis dispensary",
        subject="Permit Issue: 1012 E 55th Street - cannabis dispensary occupancy change",
        body="A business owner is opening a cannabis dispensary at 1012 E 55th Street. She was told she needs to change the occupancy from Commercial/Non-Office to Mercantile. Her previous location at 7200 Wornall Road did not require this. Why is a change of occupancy required at this location?",
    ),
    # ── C3: Zoning ──────────────────────────────────────────────────────────
    TestCase(
        name="C3.1 Used car dealership split-zoned lot",
        subject="Zoning Confirmation for Used Car Dealership at 4701 E Truman Rd",
        body="I am purchasing 4701 E Truman Rd which is split-zoned B4-5/R-2.5. Can I legally operate my used car dealership only on the B4-5 portion? Is there any restriction related to the split zoning that would prevent me from placing vehicles, office, or operations strictly within the commercial area?",
    ),
    TestCase(
        name="C3.2 Outdoor storage on B3 zoned lot",
        subject="119 NE Harlem Rd - gravel parking or outdoor storage",
        body="I own the property at 119 NE Harlem Rd. I wanted to clarify if I can use the property as a gravel parking lot or as a gravel lot used for storing mobile outdoor sheds. The current zoning is B3-2.",
    ),
    TestCase(
        name="C3.3 Industrial site setbacks and overlay districts",
        subject="Overlay District Inquiry - 12101 N Ambassador Dr",
        body="I'm working on an Industrial preliminary site at 12101 N Ambassador Dr, Kansas City, MO 64163. I need information about setbacks, landscape strips/buffers, and possible overlay districts that would apply.",
    ),
    TestCase(
        name="C3.4 Permitted uses for B3-2 zoned units",
        subject="Occupancy Information - 3401-3405 E 12th St",
        body="I would like to know the permitted occupancy for units at 3405, 3403, and 3401 E 12th St, Kansas City MO 64127. I am looking for what type of businesses can set up in those units. The zoning is B3-2.",
    ),
    # ── C4: Signage ─────────────────────────────────────────────────────────
    TestCase(
        name="C4.1 Monument sign at 3830-3835 Main Street",
        subject="Sign Design Codes - monument sign at 3830-3835 Main Street",
        body="I am proposing signs to a potential client at 3830-3835 Main Street and wanted to see the rules/regulations around a possible Monument sign. Would we be allowed to erect a monument sign in between both buildings? It would not be in the public walkway and would not block traffic.",
    ),
    TestCase(
        name="C4.2 Projecting wall sign DX-15 zone",
        subject="Zoning DX-15 Downtown Mixed Use - 3 sided sign at 117 W 17th Street",
        body="We have a project at 117 W 17th Street zoned DX-15 Downtown Mixed Use. Our client wants to install a 3-sided radially mounted sign on their building at the Northwest corner. Does the square footage change on a 3-sided sign?",
    ),
    TestCase(
        name="C4.3 FIFA temporary signage across multiple zones",
        subject="2026 FIFA temporary signage - multiple locations",
        body="Will KCMO be allowing temporary signage for FIFA? We have a client requesting signage for their existing buildings at three locations: 9201 State Line Road (Zone B2-2), 9400 Ward Parkway (Zone O-5), and 9450 Ward Parkway (Zone UR). Is outdoor advertising allowed in these zones?",
    ),
    TestCase(
        name="C4.4 Signage eligibility at 7557 NW Cookingham Dr",
        subject="Signage and Outdoor Advertising Eligibility - 7557 NW Cookingham Dr",
        body="I am conducting due diligence on 7557 NW Cookingham Drive (Platte County). Please confirm the zoning designation and whether on-premise signage (monument, pole, and/or wall signs) is permitted. Also confirm if the property is eligible for an outdoor advertising sign under Section 88-445-14 given its proximity to I-435.",
    ),
    TestCase(
        name="C4.5 Pylon sign height at 5701 Longview Rd",
        subject="Signage - Sonesta Essential 5701 Longview Road",
        body="I am working on a signage package for a new Sonesta Essential at 5701 Longview Road, Kansas City, MO 64137. I would like to propose a hi-rise sign. Can you let me know if a 50-foot OAH pylon sign is allowable in that area?",
    ),
    # ── C5: General Development ─────────────────────────────────────────────
    TestCase(
        name="C5.1 Townhome development permit process",
        subject="Orchards at Shoal Creek - townhome development questions",
        body="We are developing a townhome community at 2 NW Shoal Creek Parkway. When we go for building permits, do townhomes fall under the residential code or commercial? What is the process for submitting and obtaining building permits? Where can I find permit requirements? Are there other governmental fees beyond water/sewer tap fees?",
    ),
    TestCase(
        name="C5.2 Design criteria frost depth wind velocity",
        subject="Kansas City Building Codes - Design Criteria",
        body="I need design criteria information for a project in Kansas City including frost depth, wind velocities, and exposure categories. Should I fully focus on the IBC 2018 for all these parameters?",
    ),
    TestCase(
        name="C5.3 Steel storage building permit requirements",
        subject="Building Permitting Questions - 911 Blue Ridge Road steel building",
        body="We have a client at 911 Blue Ridge Road MO 64137 wanting a galvanized steel building 60x100x17 for garage storage. Do you require site-specific or are generic drawings sufficient? Any specific foundation specs? What fees are needed?",
    ),
    TestCase(
        name="C5.4 Accessory storage structure at nursery",
        subject="5901 NE 96th Street - 1200 sf accessory storage structure",
        body="I have a question about 5901 NE 96th Street, a nursery/landscape business. We would like to see if there are any general prohibitions against placing an approximately 1200 sf accessory storage structure on this site.",
    ),
    # ── R1: General Remodeling ──────────────────────────────────────────────
    TestCase(
        name="R1.1 Setback requirements for vacant R-6 lot",
        subject="Setback requirements for 507 NW Sagamore Lane",
        body="I am writing to request the specific setback requirements for 507 NW Sagamore Lane, Kansas City, MO 64116. The lot is zoned R-6. I need front yard setback (and whether neighborhood averaging applies), side yard setbacks, rear yard setback, maximum lot coverage, and whether a 100% replacement area is needed for the septic system.",
    ),
    TestCase(
        name="R1.2 SIP panel construction allowed",
        subject="SIP panel construction codes KCMO",
        body="I am trying to find the building codes for SIP panel construction and see if these panels meet the current requirements of KCMO.",
    ),
    TestCase(
        name="R1.3 Firewall inspection between house and garage",
        subject="Firewall inspection between house and garage required?",
        body="Do I have to have the firewall between the house and the garage inspected? The inspector said we need to call it in but my sheetrocker is confused. They do roughly 30-40 houses a month all over Kansas City and never call in an inspection for the drywall. Is the inspector accurate?",
    ),
    TestCase(
        name="R1.4 Bath fan venting into attic grandfathered",
        subject="DIY bathroom remodel - bath fan venting into attic",
        body="DIY remodel of bathroom, replacing tub with shower. In the past they put in a bath fan above tub that vented into the attic. Would putting in a new bath fan venting into the attic be grandfathered in? If not, I will not have a bath fan since the window is bigger than 3 sq ft.",
    ),
    TestCase(
        name="R1.5 Nailing pattern code reference",
        subject="Nailing pattern code reference for blocking",
        body="My question is about the additional blocking we were told we need to add for a 6/12 nailing pattern. Can you point me to the portion of the current code KC is using that this falls under? I need it to explain to the homeowner what the additional costs and change order will be for.",
    ),
    # ── R2: ADUs / Detached Structures / Garages ────────────────────────────
    TestCase(
        name="R2.1 Detached garage requirements",
        subject="1 car detached garage - requirements, permits, cost",
        body="I would like to inquire about all information needed to have a 1 car detached garage put up on my property. What are the requirements for locations, size, permits, cost, plans, and all other details?",
    ),
    TestCase(
        name="R2.2 Setbacks and easements for detached structure",
        subject="Setback and Easements - 9325 Madison Avenue",
        body="Could you please verify setback and easements on a customer's property at 9325 Madison Avenue KCMO 64114?",
    ),
    TestCase(
        name="R2.3 Deck and screened porch survey requirement",
        subject="Residential deck and screened porch - site documentation required",
        body="I'm planning a residential project in Kansas City MO (ZIP 64157): a 14x24 deck with composite decking and aluminum guard/handrails, and a 14x16 gable roof over a screened-in porch attached to the dwelling. The structure will be more than 10 feet from the property line. Is a sealed/staked survey required or will a site plan suffice?",
    ),
    TestCase(
        name="R2.4 Detached garage setback requirements",
        subject="Detached garage setbacks - 36x30 garage",
        body="Proposing a detached garage 36 feet long by 30 feet wide. What are the boundary setbacks off the property line?",
    ),
    TestCase(
        name="R2.5 Attached vs detached garage requirements",
        subject="Permitting process and code requirements for garage",
        body="I'm reaching out regarding permitting process and code requirements for either a detached or attached garage. I'm just beginning to research my options for a building and wasn't able to locate city requirements and limitations of materials, heights, etc.",
    ),
    # ── R3: General Development ─────────────────────────────────────────────
    TestCase(
        name="R3.1 New residential build permit process",
        subject="New Residential Build Permit process",
        body="We are looking to build in Kansas City and need to know the process for a New Residential Build Permit. Is there a permit to fill out? Please send the application and a schedule of the build process.",
    ),
    TestCase(
        name="R3.2 Demolition and rebuild process",
        subject="Demolition and rebuild questions - 6931 Prospect Ave",
        body="I have questions regarding demolition and rebuild for 6931 Prospect Ave. Is it possible to work with one person? Do you have preferred plumbers, architects, surveyors? What is allowed for rebuild in this area?",
    ),
    TestCase(
        name="R3.3 Addition setback from property line",
        subject="Home addition setback - R-6 zoned property",
        body="The owner of this property is considering adding on the east side of the home. The KCMO parcel viewer shows the yellow property line and the red lot line. Can we do an addition maintaining 8-foot setback from the yellow property line? Does the lot line come into play?",
    ),
    TestCase(
        name="R3.4 Infill lot stormwater and permit process",
        subject="Single-family construction on infill lots - stormwater and permit process",
        body="I am preparing for single-family construction on two vacant parcels: 2205 NE 39th Terrace and 3912 N Jackson Ave. Will a separate stormwater review be required? Can single-family infill homes be submitted directly for building permit through CompassKC? Are there additional code requirements specific to infill lots?",
    ),
    TestCase(
        name="R3.5 Exterior wall sheathing IRC requirements",
        subject="IRC requirements for exterior wall sheathing",
        body="I am requesting clarification regarding the International Residential Code requirements for exterior wall sheathing as adopted by Kansas City. Specifically, whether exterior walls are required to have a solid, stable, and nailable surface for proper installation of exterior wall coverings.",
    ),
    # ── R4: Permits / Certificate of Occupancy ──────────────────────────────
    TestCase(
        name="R4.1 Handrail installation permit requirement",
        subject="Handrail install requirements - 5300 Longview Rd apartment complex",
        body="I am bidding a handrail install for an apartment complex at 5300 Longview Rd Kansas City MO 64137. The property wants handrail around sidewalks and short stair areas leading to units. It was an old office building converted to apartments. What are my requirements for installing handrail? Do I need a permit? Is it considered commercial?",
    ),
    TestCase(
        name="R4.2 Carport permit requirement",
        subject="Freestanding carport permit - 12x20 cedar pergola kit",
        body="We recently moved to Kansas City and bought a home. We would like to build a freestanding carport from a single car cedar pergola style kit from Home Depot. My plan is to put this 12x20 kit together at the backend of the driveway. Does this project require a permit?",
    ),
    TestCase(
        name="R4.3 Revised plan submittal location",
        subject="Revised plans for permit CPBR-2024-02015 - where to upload",
        body="I uploaded a revised set of plans for permit CPBR-2024-02015 last week. I attached it to the permit attachments as there was no way to add attachments to the plans section. I wasn't sure how long it generally took to review plan changes and wanted to make sure I uploaded it to the correct section. The plan number is CRBR-2024-21277 at 111 E 51st Terr.",
    ),
    TestCase(
        name="R4.4 Plumbing permit before building permit approved",
        subject="Can plumber start utility work before building permit is issued",
        body="I am working on a container home project. Can the plumber start the water and sewer utility work while the logistics are worked out with the plans for the building? I would like to do this project in phases if possible.",
    ),
    TestCase(
        name="R4.5 Express review process for resubmittal",
        subject="Express Review request for CRBR-2025-21590",
        body="I have an ongoing plan review under CRBR-2025-21590 for changes to a previously approved plan. It was not approved so I am gathering corrected documents to resubmit. I would like to request an Express Review. Do I first reach out to the original plan examiner or call 816-513-1500? Do I upload documents to CompassKC before or after calling?",
    ),
    # ── R5: 311 / Miscellaneous ─────────────────────────────────────────────
    TestCase(
        name="R5.1 Open permits and code violations records request",
        subject="Records request - open permits and violations at 5925 Crescent Avenue",
        body="For the property at 5925 Crescent Avenue, Kansas City, Missouri 64133, please provide copies of any open or outstanding code violations and associated invoices, and copies of any open, expired, or outstanding building permits and building code violations.",
    ),
    TestCase(
        name="R5.2 Tenant complaint about landlord",
        subject="Rental property complaint - 3011 E 36th Street",
        body="I have problems with my landlord at 3011 E 36th Street KCMO. A microwave including the cabinet fell on me and it took her 3 weeks to come out. I believe I have chipping paint. There are a variety of problems she never takes seriously.",
    ),
    TestCase(
        name="R5.3 Pig permit for pet pig",
        subject="How do I apply for a pig permit",
        body="How do I apply for a pig permit? She's a kunekune pig that's a family pet. She plays fetch and plays.",
    ),
    TestCase(
        name="R5.4 RV parking rules on residential property",
        subject="RV parking rules - 3023-3025 Cleveland Ave",
        body="I have recently purchased 3023-3025 Cleveland Ave and wanted to confirm RV rules. I understand I can park up to 3 RVs on my property if they are set behind the main house and need to reside on a concrete pad. Can you confirm this understanding and any other placement guidelines?",
    ),
    TestCase(
        name="R5.5 Boarding up vacant building",
        subject="Preventing vandalism to vacant building - 6515 Independence Ave",
        body="We have recently temporarily closed down the property at 6515 Independence Avenue 64125 to conduct a comprehensive inspection. We want to know what we need to do to prevent vandalism to the vacant building. We are concerned about theft and people entering and starting a fire.",
    ),
]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
SEPARATOR = "─" * 72


def run_test(tc: TestCase, index: int) -> dict:
    """Run a single test case. Returns a result dict for JSON output."""
    print(f"\n{SEPARATOR}")
    print(f"TEST {index:02d}/{len(TEST_CASES)}: {tc.name}")
    print(f"Subject : {tc.subject}")
    print(f"Body    : {textwrap.shorten(tc.body, width=90)}")
    print(SEPARATOR)

    result = {
        "index": index,
        "name": tc.name,
        "subject": tc.subject,
        "body": tc.body,
        "response": None,
        "error": None,
    }

    try:
        response = _invoke_agent(email_id=f"test-{index:03d}", subject=tc.subject, body=tc.body)
        result["response"] = response
        print("\nRESPONSE:")
        print(textwrap.indent(response.strip(), "  "))
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
        result["error"] = error_msg
        print(f"\n  ❌  ERROR: {error_msg}")

    return result


def main() -> None:
    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    output_file = f"test_results_{timestamp}.json"

    print(f"\nKCMO Agent Live Test — {len(TEST_CASES)} inquiries")
    print(f"KB ID      : {os.environ['KNOWLEDGE_BASE_ID']}")
    print(f"Model ID   : {os.environ['BEDROCK_MODEL_ID']}")
    print(f"Bucket     : {os.environ['CRAWLER_BUCKET_NAME']}")
    print(f"Prefix     : {os.environ['CRAWLER_BUCKET_PREFIX']}")
    print(f"Output     : {output_file}")

    results = [run_test(tc, i + 1) for i, tc in enumerate(TEST_CASES)]

    # Save full results to JSON
    output = {
        "run_timestamp": timestamp,
        "kb_id": os.environ["KNOWLEDGE_BASE_ID"],
        "model_id": os.environ["BEDROCK_MODEL_ID"],
        "total": len(results),
        "errors": sum(1 for r in results if r["error"]),
        "results": results,
    }
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    errors = [r for r in results if r["error"]]
    print(f"\n{SEPARATOR}")
    print(f"Done. {len(results)} inquiries processed, {len(errors)} errors.")
    if errors:
        print("Errors:")
        for r in errors:
            print(f"  - {r['index']:02d}: {r['name']} → {r['error']}")
    print(f"Results saved to: {output_file}")

    # Windows desktop notification
    try:
        import subprocess
        msg = f"{len(results) - len(errors)}/{len(results)} succeeded. Saved to {output_file}"
        subprocess.run([
            "powershell", "-Command",
            f"[System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms') | Out-Null;"
            f"$n = New-Object System.Windows.Forms.NotifyIcon;"
            f"$n.Icon = [System.Drawing.SystemIcons]::Information;"
            f"$n.Visible = $true;"
            f"$n.ShowBalloonTip(5000, 'KCMO Agent Test Complete', '{msg}', [System.Windows.Forms.ToolTipIcon]::Info);"
            f"Start-Sleep -Seconds 6; $n.Dispose()"
        ], check=False)
    except Exception:
        pass  # notification is best-effort


if __name__ == "__main__":
    main()
