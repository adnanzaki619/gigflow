"""The pay range read from the text of a post (`gigflow.pay`): conservative, no guess when unclear."""
import pytest

from gigflow import pay
from gigflow.pay import PayRange


@pytest.mark.parametrize("text,region,expected", [
    # dollars: the region decides a bare "$"
    ("The base salary range is $120,000 - $145,000.", "Canada", PayRange("CAD", 120000, 145000, "year")),
    ("The base salary range is $120,000 - $145,000.", "United States", PayRange("USD", 120000, 145000, "year")),
    ("The base salary range is $120,000 - $145,000.", "", PayRange("$", 120000, 145000, "year")),
    ("Compensation: CAD 120K–145K", "", PayRange("CAD", 120000, 145000, "year")),
    ("Pay: $120-145k a year", "Canada", PayRange("CAD", 120000, 145000, "year")),
    ("Salary $120K - $145K USD", "Canada", PayRange("USD", 120000, 145000, "year")),
    ("Range: $120,000 to $145,000 CAD annually.", "", PayRange("CAD", 120000, 145000, "year")),
    ("between USD 140,000 and 160,000 per year", "", PayRange("USD", 140000, 160000, "year")),
    ("CA$131,800 - CA$150,000 plus equity", "United States", PayRange("CAD", 131800, 150000, "year")),
    ("CAD $120,000 - $145,000", "United States", PayRange("CAD", 120000, 145000, "year")),
    ("USD $150,000 \u2013 USD $180,000", "Canada", PayRange("USD", 150000, 180000, "year")),
    # French Canadian: spaces (also no-break spaces) as thousands separators, the sign after the amount
    ("Salaire : 120 000 $ à 145 000 $ par année", "Canada", PayRange("CAD", 120000, 145000, "year")),
    ("Salaire : 120 000 $ à 145 000 $", "Canada", PayRange("CAD", 120000, 145000, "year")),
    ("Taux horaire : 45,50 $ à 60 $ de l'heure", "Canada", PayRange("CAD", 45.5, 60, "hour")),
    # pounds and euros
    ("Salary: £50,000 - £60,000 per annum", "United Kingdom", PayRange("GBP", 50000, 60000, "year")),
    ("Gehalt: €60.000 - €70.000", "", PayRange("EUR", 60000, 70000, "year")),
    ("EUR 65k-75k", "", PayRange("EUR", 65000, 75000, "year")),
    # hourly
    ("$45 - $60 per hour", "United States", PayRange("USD", 45, 60, "hour")),
    ("Hourly rate: $38.50-$44.00", "Canada", PayRange("CAD", 38.5, 44, "hour")),
    ("US$55–70/hr", "", PayRange("USD", 55, 70, "hour")),
    # the same range twice (board summary and the text) is one range
    ("Compensation: $120K – $145K\n\nThe base salary range is $120,000 - $145,000.", "Canada",
     PayRange("CAD", 120000, 145000, "year")),
    # one range per region: the region's
    ("US: $160,000 to $200,000 USD; Canada: $100,000 - $130,000 CAD", "Canada", PayRange("CAD", 100000, 130000, "year")),
])
def test_ranges_read(text, region, expected):
    assert pay.parse(text, region) == expected


@pytest.mark.parametrize("text,region", [
    ("No pay stated.", "Canada"),
    ("You have 3-5 years of experience and lead 100-200 users.", "Canada"),  # no currency
    ("$45 - $60", "Canada"),  # hourly or thousands?
    ("$8,000 - $9,000 per month", "Canada"),  # monthly is not read
    ("We raised $10-20 million in our Series B.", "United States"),
    ("Zone A: $150,000 - $180,000; Zone B: $135,000 - $162,000", "United States"),  # two ranges, no pick
    ("US: $160,000 to $200,000 USD; UK: £90,000 - £110,000", "Canada"),  # two currencies, neither the region's
    ("$120,000 - £145,000", ""),  # two currencies inside one range
    ("$145,000 - $120,000", "Canada"),  # upside down
    ("$5 - $8 per hour", "Canada"),  # below any real wage: a misread
    ("$120,000 per year", "Canada"),  # one figure is not a range
    ("$60 - $80 per hour or $120,000 - $160,000 per year", "Canada"),  # hourly and yearly: two ranges
])
def test_unclear_text_gives_no_range(text, region):
    assert pay.parse(text, region) is None


def test_labels_and_yearly_top():
    assert PayRange("CAD", 120000, 145000, "year").label == "CAD 120,000-145,000"
    assert PayRange("USD", 45.5, 60, "hour").label == "USD 45.5-60/hour"
    assert PayRange("USD", 45, 60, "hour").yearly_high == 60 * 2080
    assert PayRange("GBP", 50000, 60000, "year").yearly_high == 60000
