# 03 Vendor quotation: Tidewell TF-0412-B, spreadsheet (FICTIONAL TEST DOCUMENT)

Everything in this file is fictional. Tidewell Fluid Systems (Ireland) Ltd is an invented company, the Irish sales office of an invented US manufacturer.

## Render notes (not part of the document)
- Render to an XLSX named `Tidewell_Quote_TF-0412-B.xlsx` (ProjectDocument id `doc_b_quote_tidewell`, doc_type `quotation`, file_format `xlsx`) with exactly the three sheets below.
- Cells are written as `Cell: value`. Where a line says MERGED, merge the stated range and put the value in the top left cell.
- Where a cell shows a formula, store it as a real formula. Also store the cached value shown after `=>`.
- Dates are US format (MM/DD/YYYY) because the vendor's quoting system is American. Store them as text exactly as written, not as Excel dates.
- Column widths are not important. Do not add any other sheets, hidden or visible.

=== DOCUMENT TEXT STARTS ===
SHEET 1: Quote

A1:F1 MERGED: TIDEWELL FLUID SYSTEMS (IRELAND) LTD - QUOTATION
A2: Quotation no.
B2: TF-0412-B
C2: Date
D2: 02/19/2027
E2: Valid until
F2: 03/21/2027
A3: Supersedes
B3: TF-0412-A dated 02/11/2027 (USD 274,500.00)
A4: Customer
B4: Project Beta (fictional), Cork, Ireland
A5: Reference
B5: Section 23 21 23 chilled water pumps
A6: Prepared by
B6: Marcus Delahunty, +353 1 555 0230

A8: Line
B8: Description
C8: Qty
D8: Unit price USD
E8: Line total USD
A9: 1
B9: End-suction pump set with 25 HP motor, baseplate, coupling guard (tags CHWP-1 to 3)
C9: 3
D9: 78,000.00
E9: =C9*D9 => 234,000.00
A10: 2
B10: Variable frequency drive, factory mounted on motor, IP55
C10: 3
D10: 11,000.00
E10: =C10*D10 => 33,000.00
A11: (blank)
B11: TOTAL EXW (USD)
E11: =SUM(E9:E10) => 267,000.00
A12: (blank)
B12: Equivalent in EUR at our reference rate of 1.0800 USD per EUR (rate as of 02/19/2027; final EUR price fixed at order date)
E12: =E11/1.08 => 247,222.22

SHEET 2: Technical

A1:C1 MERGED: TECHNICAL DATA PER PUMP SET (US customary units)
A2: Parameter
B2: Value
C2: Unit
A3: Rated flow
B3: 600
C3: US gpm
A4: Total dynamic head
B4: 105
C4: ft
A5: Pump efficiency at rated point
B5: 79
C5: percent
A6: Motor power (nameplate)
B6: 25
C6: HP
A7: Motor speed
B7: 1775
C7: rpm
A8: Motor supply
B8: 400 V, 3 phase, 50 Hz, premium efficiency (IE3)
C8: (blank)
A9: Enclosure
B9: TEFC, IP55, class F
C9: (blank)
A10: Casing maximum working pressure
B10: 250
C10: psi
A11: Flanges
B11: 6 in nominal (DN150), PN16 drilled to EN 1092-2
C11: (blank)
A12: Sound pressure level
B12: 75
C12: dBA at 3 ft
A13: Shaft seal
B13: Mechanical, silicon carbide / silicon carbide
C13: (blank)
A14: Shipping weight per set
B14: 1,840
C14: lb
A15: Test
B15: Hydraulic performance test to ISO 9906 Grade 2B

SHEET 3: Terms

A1:B1 MERGED: COMMERCIAL TERMS
A2: Price basis
B2: EXW Tidewell works (USA), Incoterms 2020
A3: Currency
B3: USD
A4: Lead time
B4: 12 weeks EXW from receipt of order and approved submittals
A5: Transit
B5: Sea and road freight to Cork is typically 3 to 4 weeks door to door, arranged by the buyer
A6: Not included
B6: Freight, marine insurance, export and import documentation, import duty and VAT, unloading at site
A7: Warranty
B7: 24 months from commissioning, not exceeding 30 months from shipment
A8: Payment
B8: 30 percent with order, 70 percent net 30 days from notice of readiness for shipment
A9: Validity
B9: Until 03/21/2027
A10: Notes
B10: Prices in USD. Quantities and scope as per Sheet 1 only. Spares not included.
=== DOCUMENT TEXT ENDS ===
