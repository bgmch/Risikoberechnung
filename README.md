# Risikoberechnung

## Historische Hochwasserschaden-Referenz

Im Projektstamm ausführen:

```powershell
python .\climada_berechnung.py
```

Das Skript liest `Datendummyi\gebaeudestamm_dummy.csv` und
`Datendummyi\historische_schaeden.csv`. Es berücksichtigt Schadenfälle mit
`Schadenart = Elementarschaden` und `Schadenursache = Hochwasser`, schließt
abgelehnte Fälle aus und verwendet `GeschaetzterLeistungBetrag`. Fälle ohne
diesen Betrag bleiben als fehlend ausgewiesen und werden nicht als CHF 0
interpretiert. Das Ergebnis enthält jedes Gebäude, auch ohne historischen
Schaden, und wird nach
`Datendummyi\hochwasser_jahresverluste_historisch.csv` geschrieben.

Der Standard-Beobachtungszeitraum ist 1996-01-01 bis 2026-12-15, passend zum
Generator der Dummy-Schäden. Für reale Daten muss er mit
`--start-date` und `--end-date` auf den tatsächlichen Erfassungszeitraum
gesetzt werden. Beispiel:

```powershell
python .\climada_berechnung.py --start-date 2000-01-01 --end-date 2025-12-31
```

Diese Auswertung annualisiert beobachtete Verluste; sie ist noch keine
CLIMADA-Modellrechnung. Für CLIMADA fehlen derzeit ein Hochwasser-Hazard
(Ereignisse mit Intensitäten und Frequenzen, räumlich passend zu den
Gebäudekoordinaten) sowie eine Vulnerabilitäts-/Impact-Funktion, die
Intensitäten auf Schadensanteile abbildet. Historische Schäden allein enthalten
keine Intensitätswerte und reichen daher nicht aus, diese Funktion zu
kalibrieren. Die Dummy-Datensätze sind synthetisch und nicht für reale
Risikobewertungen geeignet.

### Wasser-Gefahrengebiete aus geodienste.ch

Optional kann die offizielle OGC-API für die behördenverbindlichen
Wasser-Gefahrengebiete abgerufen und räumlich den Gebäude-Punkten zugeordnet
werden:

```powershell
python .\climada_berechnung.py --include-hazard-map
```

Die API-Sammlung ist
[Gefahrengebiet Wasser](https://www.geodienste.ch/db/gefahrenkarten_v1_3_0/deu/ogcapi/collections/gefahrengebiet_wasser?f=html).
Sie unterstützt LV95 (EPSG:2056) und liefert unter anderem die Attribute
`kanton` und `gefahrenstufe`. Der Abruf nutzt einen um 100 m erweiterten
Bounding-Box-Filter, paginiert mit bis zu 5000 Features pro Request und filtert
anschliessend `kanton = BL` aus den Feature-Eigenschaften. Ein `kanton=BL`
Query-Parameter wird nicht verwendet; die API antwortet darauf mit HTTP 403.
Der Puffer lässt sich mit `--hazard-buffer-m 250` setzen.

Die Gebäude-CSV ergänzt `GefahrengebietWasserStufe` und
`GefahrengebietWasserTreffer`. Zusätzlich wird
`Datendummyi\hochwasser_hazard_szenarien.csv` mit räumlich zugeordneten
Tiefen-Features geschrieben: Gebäude, LV95-Koordinaten (EPSG:2056),
Prozessquelle, Jährlichkeit, Teilszenario-Wahrscheinlichkeit sowie beide
Tiefenfelder `OG` und `UG`.
Treffen mehrere Tiefenpolygone derselben Prozessquelle und Jährlichkeit einen
Gebäudepunkt, wird je Tiefenfeld der höchste veröffentlichte Wert ausgegeben.
Die API liefert einzelne numerische Meterwerte, keine Unter-/Obergrenzen;
deshalb werden die Werte unverändert übernommen und nicht als
Intervallobergrenze bezeichnet.

Ein leerer Gefahrenstufenwert bedeutet nicht automatisch, dass kein
Hochwasserrisiko besteht: Er bedeutet nur, dass kein passendes Polygon aus
dieser Sammlung gefunden wurde. Gleiches gilt für ein fehlendes
Tiefen-Feature in der Szenario-CSV.

Der OGC-Katalog enthält zusätzlich Wasser-Intensitätslayer mit Jährlichkeiten
0-30, 30-100 und 100-300 Jahre sowie ein Extremereignis. Der Tiefenlayer
`ueberschwemmung_tiefe` liefert tatsächliche numerische Tiefenwerte und
`jaehrlichkeit`/`prozessquelle`; diese werden in der Szenario-CSV räumlich den
Gebäuden zugeordnet. Diese Daten sind ein wichtiger CLIMADA-Hazard-Baustein,
aber noch kein vollständiges CLIMADA-Modell: Es werden absichtlich weder
Ereignisfrequenzen berechnet noch historische Verluste mit Intensitäten
verknüpft oder CHF-Auswirkungen modelliert. Dafür braucht es eine begründete
Übersetzung der Szenarien in Ereignisfrequenzen und eine passende
Tiefen-Schadensfunktion.

Als generische, nicht schweizspezifisch kalibrierte Referenz für eine spätere
Tiefen-Schadensfunktion kommt die JRC-Publikation
[Global flood depth-damage functions (2017)](https://publications.jrc.ec.europa.eu/repository/handle/JRC105688),
DOI [10.2760/16510](https://doi.org/10.2760/16510), infrage. Sie beschreibt
Schadensanteile nach Wassertiefe und Landnutzung; sie ist hier noch nicht
implementiert oder auf die Dummy-Schäden kalibriert.

Ein separater kantonaler Endpunkt wurde nicht verifiziert. Die geodienste.ch-
API stellt BL-Daten bereit (Feature-Eigenschaft `datenherr = BL`) und ist
derzeit die nachvollziehbare öffentliche Schnittstelle.

### CLIMADA-EAD-Vorbereitung für Wasser

`climada_ead_wasser_bl.py` ist die vorbereitende Pipeline für eine spätere
CLIMADA-Modellrechnung. Standardmässig liest sie den Gebäudestamm und die
historischen Schäden aus `Datendummyi`, exportiert CLIMADA-orientierte
Gebäude-Exposures und eine annualisierte historische Referenz und schreibt
einen Bereitschaftsbericht:

```powershell
python .\climada_ead_wasser_bl.py
```

Mit `--include-hazard-map` werden zusätzlich die vorhandenen
Wassertiefen-Szenarien aus der bestehenden Kartenintegration abgerufen:

```powershell
python .\climada_ead_wasser_bl.py --include-hazard-map
```

Eine Ausgabe von `climada_datenaufbereitung.py` kann explizit als
Gebäudequelle verwendet werden:

```powershell
python .\climada_ead_wasser_bl.py `
  --buildings .\gebaeude_climada_worst_case.csv
```

Die Exposure-Ausgabe übernimmt nur Gebäude mit einem vorhandenen
`GebaeudeNeuwert` von mindestens CHF 20'000. Gebäude ohne Neuwert und mit
tieferem Neuwert werden ausgeschlossen; die Anzahl beider Gruppen steht im
Bereitschaftsbericht. Die Kantonszugehörigkeit wird gemäss fachlicher Vorgabe
als Basel-Landschaft (BL) angenommen, obwohl sie nicht in der CSV steht.

Die optionalen CSV-Eingaben für die spätere Modellierung erwarten:

* Ereignishäufigkeiten: `EreignisId`, `JaehrlicheHaeufigkeit`
* Tiefen-Schadensfunktion: `Gebaeudeklasse`, `Wassertiefe_m`,
  `Schadensanteil` (zwischen 0 und 1, mindestens zwei Tiefenpunkte je Klasse)

Die Jährlichkeit der Gefahrenkarte wird absichtlich nicht automatisch in eine
Ereignishäufigkeit umgerechnet. Bei Verwendung einer Ausgabe von
`climada_datenaufbereitung.py` nutzt das neue Skript die gespeicherten
Originalkoordinaten für Exposures; der dort ermittelte Worst-Case-Punkt und
dessen Tiefe werden nur als Diagnose ausgegeben und nicht als
ereignisspezifischer Hazard verwendet.

Das Skript berechnet derzeit **keinen modellierten CLIMADA-EAD**. Der Bericht
weist fehlende Hazard-Szenarien, Ereignishäufigkeiten,
Vulnerabilitätskurven und CLIMADA-Abhängigkeiten aus. Der annualisierte
historische Schaden ist nur ein Vergleichswert. Die vorhandenen Dummy-Daten
sind nicht für eine reale Risikobewertung geeignet.

### Gebäudepunkte für CLIMADA vorbereiten

`climada_datenaufbereitung.py` lädt standardmässig die aktuellen
Gebäude-Polygone der amtlichen Vermessung Basel-Landschaft über den
[WFS von geodienste.ch](https://geodienste.ch/db/av_0/deu?SERVICE=WFS&REQUEST=GetCapabilities)
und verknüpft sie über `GWR_EGID` mit der Gebäudestamm-CSV. Der AV-Datensatz
wird laut Dienstinformation wöchentlich aktualisiert. Die passende Fläche
(`LCSF`) enthält Gebäudegeometrien und das EGID-Feld. WMS/WMTS sind
Kartenbilddienste; ihre Bilder eignen sich nicht für diesen EGID-Join oder
eine exakte GIS-Verschneidung.

Das Skript puffert die Gebäudepolygone standardmässig um 1,5 m und verschneidet
sie mit Hochwasser-Tiefenpolygonen. Es wählt je Gebäude einen Punkt aus der
Schnittfläche des Tiefenpolygons mit dem grössten UG-Wassertiefen-Attribut.
Innerhalb eines solchen Polygons ist der Wert konstant; für ein Maximum
einzelner Rasterzellen wäre stattdessen ein Rasterlayer erforderlich. Die
Eingabe- und Polygonlayer müssen ein korrektes CRS besitzen; Verarbeitung und
Ausgabekoordinaten erfolgen in LV95 (EPSG:2056). Die vorherigen CSV-Koordinaten
bleiben in zusätzlichen `*_Original`-Spalten erhalten.

GeoPandas installieren und das Skript aus dem Projektstamm ausführen:

```powershell
python -m pip install -r .\requirements-geospatial.txt
python .\climada_datenaufbereitung.py `
  --buildings .\Input\gebaeude.csv `
  --hazard-polygons .\Input\hochwassertiefe.gpkg `
  --output .\Output\gebaeude_climada_worst_case.csv
```

Das Tiefenfeld ist standardmässig `ueberschwemmung_tiefe_ug_in_m`. Es lässt
sich mit `--depth-column` anpassen. Für lokale Gebäude-Polygondateien kann
`--building-polygons` verwendet werden; `--polygon-egid-column` benennt deren
EGID-Feld. Bei fehlender EGID, fehlendem Polygon oder
fehlender Hochwasserüberschneidung bleiben die alten Koordinaten erhalten und
`WorstCaseStatus` kennzeichnet den Grund. Das vorhandene Dummy-CSV und
synthetische EGIDs sind nicht für eine reale Risikobewertung geeignet.
