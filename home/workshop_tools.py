"""The map workshop tools, one page each, and special situations (21 December 2026).

Shown under Info → Veiledninger → Kartverktøy (/info/map-workshop/tools/). Written from the
workshop's own labels and help texts, so the buttons named here are the buttons on the page.
Each item: slug, group, title, easy (in short), where (optional), steps, tips and related slugs.
A picture is the step's picture from the six-step guide (guide_content.WORKSHOP).
The British English is in locale/contributions/workshop_tools_20261221.json; a «label» here is
a “label” there, with the same words as the button (checked by test_workshop_tools_20261221).
"""
from django.utils.translation import gettext_lazy as _

GROUPS = [
    ('image', _('Steg 1: Bildet')),
    ('regions', _('Steg 2: Regioner')),
    ('terrain', _('Steg 3: Land, sjø og kyst')),
    ('names', _('Steg 4: Navn, kyster og kanaler')),
    ('centres', _('Steg 5 og 6: Forsyningssentre og kontroll')),
    ('after', _('Etter kartet')),
    ('situations', _('Spesielle situasjoner')),
]

TOOLS = [
    {
        'slug': 'kartbilde', 'group': 'image', 'picture': 'workshop-step1',
        'title': _('Et godt kartbilde'),
        'easy': _('Kartverkstedet leser grensene fra bildet ditt. Mørke streker blir grenser, og flatene mellom dem blir regioner. Et rent bilde sparer deg for mye arbeid senere.'),
        'where': _('Før steg 1'),
        'steps': [
            _('Bruk et PNG- eller JPG-bilde på høyst 8 MB, 8 000 piksler per side og 16 megapiksler totalt. Er bildet større, beskjær det eller gjør det mindre først.'),
            _('Tegn alle grenser som tydelige, mørke streker på lys bakgrunn. Svart på hvitt gir best resultat.'),
            _('Sørg for at hver region er helt lukket. En liten åpning i en strek gjør at to regioner flyter sammen til én.'),
            _('Del også havet inn med streker. Hvert havområde blir en egen region, akkurat som landområdene. Kanten av bildet regnes også som grense.'),
            _('Fjern navn, tall, symboler og piler fra bildet. Alt som er mørkt, leses som grenser.'),
        ],
        'tips': [
            _('Du trenger ikke fargelegge land og sjø. Det velger du selv i steg 3.'),
            _('Tynne, jevne streker gir penere grenser enn tykke eller uklare streker.'),
            _('Små feil i bildet kan rettes i steg 2, men det går raskere å rette dem i bildet før du laster det opp.'),
        ],
        'related': ['gjenkjenning', 'tekst-i-bildet', 'manglende-grense'],
    },
    {
        'slug': 'gjenkjenning', 'group': 'image', 'picture': 'workshop-step1',
        'title': _('Innstillingene for gjenkjenning'),
        'easy': _('I steg 1 bestemmer tre innstillinger hvordan bildet leses. Du ser resultatet i en forhåndsvisning før noe lagres.'),
        'where': _('Steg 1: Last opp kart'),
        'steps': [
            _('Velg bildet og trykk «Lag forhåndsvisning».'),
            _('«Mørkhetsgrense» bestemmer hvor mørk en piksel må være for å regnes som grense. Blir grenser borte, øker du den. Blir skygger og flekker til grenser, senker du den.'),
            _('«Minste regionstørrelse» er i piksler. Lyse flater som er mindre, blir ikke egne regioner. De vises som ufordelte områder som du fordeler i steg 2.'),
            _('«Grenseforenkling» gjør grensene glattere. 0,75 fjerner små pikselhakk, 0 beholder alle detaljer, og høyere tall gir enklere grenser.'),
            _('Se på forhåndsvisningen, juster og lag en ny til du er fornøyd. Godta den, så lagres regionene.'),
        ],
        'tips': [
            _('Under «Spillbart område og bredde på grensestreker» kan du skjære bort en del av bildet, for eksempel en tegnforklaring i kanten. Fyll ut alle fire feltene. Koordinatene regnes fra øvre venstre hjørne.'),
            _('«Største avstand inn i mørke streker» begrenser hvor langt en region kan vokse inn i tykke streker. Store mørke felt blir stående som ufordelte, så du kan se på dem.'),
            _('Forhåndsvisningen endrer ikke det lagrede kartet før du godtar den.'),
            _('Laster du opp et nytt bilde etter at du har jobbet i de andre stegene, får regionene nye ID-er, og navn, terreng og SC må gjøres på nytt. Små feil retter du heller i steg 2.'),
        ],
        'related': ['kartbilde', 'ufordelte', 'smaa-oyer'],
    },
    {
        'slug': 'regionredigering', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Velge regioner og regionredigeringen'),
        'easy': _('Alle endringer i steg 2 gjøres i regionredigeringen. Du velger regioner, ser endringen på en kopi av kartet og godtar den når den ser riktig ut.'),
        'where': _('Steg 2: Rediger regioner'),
        'steps': [
            _('Velg «Valgmodus»: «Hele regioner» velger hele regioner, «Isolert områdedel» velger bare én adskilt del av en region, for eksempel én øy, og «Ufordelte områder» velger skraverte flater som ikke hører til noen region.'),
            _('Klikk regioner på kartet eller i listen. Slå på «Velg flere» for å velge to eller flere. Søkefeltet finner en region etter navn eller ID.'),
            _('Trykk «Åpne regionredigering». Under «Hva vil du gjøre?» velger du hva som skal skje. Bare valgene som passer til utvalget, vises.'),
            _('Fyll ut valgene, kryss av for at du har kontrollert navn, SC og data som påvirkes, og trykk «Oppdater kartkopien». Nå ser du endringen på kopien.'),
            _('Du kan gjøre flere endringer på kopien etter hverandre. Når alt ser riktig ut, trykker du «Godta utkast og lagre kart» under kartet.'),
        ],
        'tips': [
            _('Det lagrede kartet endres ikke før du godtar. Ser kopien feil ut, kan du trykke «Forkast utkast» og begynne på nytt.'),
            _('Før du godtar, viser siden hvilke region-ID-er som forsvinner. Startoppsett og partier som allerede bruker kartet, beholder sin egen låste versjon.'),
            _('Ctrl + rullehjulet zoomer. Midtknappen eller «Flytt kartet» flytter kartet.'),
        ],
        'related': ['slaa-sammen', 'del-i-to', 'overfore-skille-ut', 'ufordelte'],
    },
    {
        'slug': 'slaa-sammen', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Slå sammen regioner'),
        'easy': _('Ble ett område delt i flere regioner, slår du dem sammen til én. Den ene er målregionen og beholder ID og terreng.'),
        'where': _('Steg 2 → Åpne regionredigering → «Slå sammen de valgte regionene til én»'),
        'steps': [
            _('Slå på «Velg flere» og velg regionene som skal bli én. De må grense til hverandre.'),
            _('Åpne regionredigeringen og velg «Slå sammen de valgte regionene til én».'),
            _('Velg målregionen. Den beholder region-ID og terreng, så velg gjerne den som allerede har navn, SC eller brukes i et startoppsett.'),
            _('Velg navnet: behold målregionens navn, bruk navnet til en av de andre, eller skriv et nytt.'),
            _('Har flere av regionene SC, velger du hvilket SC som beholdes, eller at SC fjernes. Har de ulik kyststatus, velger du hvilken som gjelder.'),
            _('Oppdater kartkopien, kontroller og godta.'),
        ],
        'tips': [
            _('Regioner som ikke grenser til hverandre, for eksempel en øy og fastlandet, slår du sammen med «Knytt sammen separate deler» i stedet.'),
            _('Har du valgt bare én region, er «Slå sammen med en nabo» en snarvei: regionen går inn i naboen du velger.'),
            _('Skal du gjøre mange sammenslåinger, bruker du listen: velg regionene i den første og en målregion, trykk «Legg i listen», og fortsett med de neste. «Beregn listen» gjør alle på én gang.'),
            _('Blokkerte områder kan bare slås sammen med andre blokkerte områder. Endre terrenget i steg 3 først hvis området skal åpnes.'),
            _('Har regionene ulikt terreng, får den nye regionen målregionens terreng. Du kan endre det i steg 3.'),
            _('Skal land og sjø bli én region der vannet fortsatt vises, bruker du en amfibisk region.'),
        ],
        'related': ['oyer', 'amfibisk', 'del-i-to'],
    },
    {
        'slug': 'del-i-to', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Dele en region i to'),
        'easy': _('Er en region for stor, eller mangler en grense i bildet, deler du regionen langs en linje du tegner på kartet.'),
        'where': _('Steg 2 → Åpne regionredigering → «Del regionen i to (tegn en delelinje)»'),
        'steps': [
            _('Velg én region og trykk «Åpne regionredigering».'),
            _('Velg «Del regionen i to (tegn en delelinje)».'),
            _('Klikk på kartet der linjen skal begynne og der den skal slutte. Klikk flere punkter imellom for en buet linje. Så lenge delingen er valgt, legger klikk til punkter i stedet for å velge regioner.'),
            _('«Angre siste punkt» og «Tøm linjen» retter linjen. Slå på «Flytt kartet» hvis du vil flytte kartet uten å tegne.'),
            _('Oppdater kartkopien, kontroller de to delene og godta.'),
        ],
        'tips': [
            _('Linjen må gå tvers over regionen. En ende som slutter inne i regionen, forlenges av seg selv rett fram til nærmeste kant.'),
            _('Delen med SC-merket beholder region-ID, SC, startoppsett og manuelle forbindelser og blir «del 1». Uten SC beholder den største delen ID-en. Den andre delen får ny ID, samme terreng og ingen SC.'),
            _('De to delene får regionens navn med «del 1» og «del 2» etter, for eksempel «Bayern del 1». Gi dem riktige navn i steg 4.'),
            _('Én strek gjennom en ring, for eksempel et hav rundt en øy, deler den ikke i to. Da trengs en strek over begge sider.'),
            _('Deler som linjen ikke krysser, for eksempel en øy, følger den siden som ligger nærmest. Blokkerte områder kan ikke deles.'),
        ],
        'related': ['slaa-sammen', 'manglende-grense', 'amfibisk'],
    },
    {
        'slug': 'overfore-skille-ut', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Overføre eller skille ut en del'),
        'easy': _('En region kan bestå av flere adskilte deler, for eksempel et fastland og noen øyer. Du kan flytte én del over til en naboregion, eller gjøre den til en egen region.'),
        'where': _('Steg 2 → Valgmodus «Isolert områdedel»'),
        'steps': [
            _('Velg «Isolert områdedel» under «Valgmodus», eller velg delen i listen «Isolerte områdedeler av land og sjø».'),
            _('Klikk delen på kartet. Bare den delen markeres, ikke resten av regionen.'),
            _('Trykk «Åpne regionredigering for valgt del».'),
            _('Velg «Overfør valgt områdedel til en naboregion» og velg naboen, eller «Skill ut valgt områdedel som egen region».'),
            _('Oppdater kartkopien og godta.'),
        ],
        'tips': [
            _('Resten av den opprinnelige regionen er som før.'),
            _('En del som skilles ut, får en ny ID. Velg land eller sjø for den i steg 3, og gi den navn i steg 4.'),
        ],
        'related': ['oyer', 'del-i-to', 'regionredigering'],
    },
    {
        'slug': 'oyer', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Øyer'),
        'easy': _('En øy kan være en egen region, høre til en region på fastlandet, eller fjernes og bli sjø.'),
        'where': _('Steg 2 → Åpne regionredigering'),
        'steps': [
            _('En øy som skal høre til en region på land: slå på «Velg flere», velg øya og landregionen, og velg «Knytt sammen separate deler (for eksempel en øy og fastlandet)». De må ha samme terreng.'),
            _('En øy som ikke skal være med: velg den og velg «Fjern øya og fyll med sjø». Øya blir en del av havet rundt.'),
            _('Har en region flere øydeler, og bare én skal bort, velger du den med «Isolert områdedel» og velger «Fjern bare valgt øydel i gruppert region».'),
            _('En øy som skal være en egen region, trenger ingen endring her. Gi den land i steg 3 og et navn i steg 4.'),
        ],
        'tips': [
            _('En flåte kommer ikke av seg selv mellom alle delene av en region med øyer. Se «Separate flåtekyster» om hvordan øydeler kan dele én kyst.'),
            _('En øy uten hærforbindelse til annet land er helt i orden: hærer kommer dit med konvoi. Kontrollen i steg 6 viser det bare som en advarsel.'),
        ],
        'related': ['oy-til-land', 'smaa-oyer', 'flatekyster'],
    },
    {
        'slug': 'ufordelte', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Ufordelte områder'),
        'easy': _('Skraverte flater på kartet hører ikke til noen region ennå. Det er ofte rester av tykke streker, tekst eller små flekker. Du fordeler dem i steg 2.'),
        'where': _('Steg 2 → Valgmodus «Ufordelte områder»'),
        'steps': [
            _('Velg «Ufordelte områder» under «Valgmodus». Klikk flatene, eller dra en ramme med venstre museknapp. Bare flater som ligger helt innenfor rammen, blir valgt.'),
            _('Åpne regionredigeringen og velg hva som skal skje: «Tildel ufordelt flate til en eksisterende region», «Kombiner med omkringliggende territorium», «Fest valgte ufordelte områder til én region» eller «Behold ufordelt område som egen region».'),
            _('Oppdater kartkopien og godta.'),
        ],
        'tips': [
            _('Har du mange flater, bruker du listen: velg flater og en målregion, trykk «Legg i listen», og fortsett med de neste. «Beregn listen» gjør alt på én gang.'),
            _('Sikre flater har bare én mulig region, for eksempel fordi de er omsluttet av den. Mørke flater som kan være øyer, tas aldri med av seg selv.'),
            _('Ufordelte områder blir aldri land eller sjø av seg selv. De blir stående skravert til du fordeler dem.'),
        ],
        'related': ['gjenkjenning', 'tekst-i-bildet', 'smaa-oyer'],
    },
    {
        'slug': 'amfibisk', 'group': 'regions', 'picture': 'workshop-step2',
        'title': _('Amfibisk region: land og sjø i én'),
        'easy': _('I en amfibisk region hører et stykke sjø til en landregion og vises fortsatt som vann. Hærer og flåter kan stå der, som i Danmark og Konstantinopel på det klassiske kartet.'),
        'where': _('Steg 2 → Åpne regionredigering → «Slå sammen land og sjø til én amfibisk region (vannet vises fortsatt)»'),
        'steps': [
            _('Slå på «Velg flere» og velg landregionen og én eller flere sjøregioner som grenser til den.'),
            _('Velg «Slå sammen land og sjø til én amfibisk region (vannet vises fortsatt)», med landregionen som målregion.'),
            _('Oppdater kartkopien, kontroller og godta.'),
        ],
        'tips': [
            _('Landregionen beholder ID, navn, SC og tilordninger. Vannet tegnes som vann i alle kartvisninger, også i spillet.'),
            _('Hav som bare møttes gjennom dette vannet, er ikke lenger naboer. Slik hindrer du at flåter seiler rett gjennom et sund.'),
            _('Grenser vannet til et annet landområde, kan flåter seile mellom de to områdene. Et område som bare grenser til slikt vann, blir også kyst.'),
            _('Går vannet tvers gjennom regionen, er begge sidene én kyst. En flåte kan seile inn på den ene siden og ut på den andre.'),
            _('Mangler disse forbindelsene på et eldre kart, trykker du «Beregn kyster og forbindelser på nytt» i steg 3.'),
            _('Skal bare en del av et hav høre til regionen, deler du havet først med «Del regionen i to».'),
            _('Navnet, SC-merket og hæren plasseres på landdelen. Flåten står ved kysten.'),
        ],
        'related': ['sund', 'kanalby', 'del-i-to'],
    },
    {
        'slug': 'terreng', 'group': 'terrain', 'picture': 'workshop-step3',
        'title': _('Land, sjø og blokkert'),
        'easy': _('I steg 3 bestemmer du hva hver region er. Hærer går på land, flåter på sjø, og begge kan stå på kysten.'),
        'where': _('Steg 3: Land, sjø og kyst'),
        'steps': [
            _('Klikk en region og velg «Regiontype»: «Land», «Sjø» eller «Blokkert / utilgjengelig». Det finnes også åpent hav og åpent land med flere plasser.'),
            _('Land som har en felles grense mot sjø, blir kyst av seg selv når du lagrer.'),
            _('Lagre med «Lagre utkast», eller gå til neste steg.'),
        ],
        'tips': [
            _('Hærer går på land og kyst. Flåter går på sjø og langs kysten.'),
            _('Et blokkert område vises på kartet, men ingen enheter kan gå inn. Det kan ikke eies, ha SC eller brukes til start, bygging eller retrett, og naboene får ingen forbindelse gjennom det.'),
            _('En berøring bare i et hjørne gir ikke kyst.'),
            _('Sjøregioner kan ikke ha SC. Setter du en region med SC til sjø, blir SC slått av.'),
            _('Med «Mal på kartet» gir du mange regioner terreng raskt.'),
        ],
        'related': ['mal-paa-kartet', 'kyststatus', 'aapent-hav-land', 'ufremkommelig'],
    },
    {
        'slug': 'aapent-hav-land', 'group': 'terrain', 'picture': 'workshop-step3',
        'title': _('Åpent hav og åpent land'),
        'easy': _('Et åpent hav eller åpent land er et stort område med flere plasser, vist som nummererte sirkler. Hver sirkel holder én enhet, så flere enheter kan være i området samtidig.'),
        'where': _('Steg 3 → «Regiontype»'),
        'steps': [
            _('Klikk regionen og velg «Åpent hav – flere nummererte sirkler» eller «Åpent land – flere nummererte sirkler».'),
            _('Velg «Antall sirkler».'),
            _('Lagre. Sirklene tegnes samlet midt i området.'),
        ],
        'tips': [
            _('En enhet i en region som grenser til området, kan flytte til hvilken som helst sirkel, og fra en sirkel videre til alle områdets naboer. Selve flaten brukes ikke av enheter.'),
            _('Numrene gjør det lett å si hvilken plass du mener, for eksempel «Nordhavet 2».'),
            _('Åpent land kan ikke ha SC. Har åpent land én kyst, kan flåter også bruke sirklene.'),
            _('Åpent hav og åpent land velges én region om gangen. De kan ikke males på kartet.'),
        ],
        'related': ['terreng', 'stort-hav'],
    },
    {
        'slug': 'kyststatus', 'group': 'terrain', 'picture': 'workshop-step3',
        'title': _('Tvinge kyst eller innland'),
        'easy': _('Kyst beregnes av seg selv ut fra grensene. Er det ikke det du vil, kan du tvinge en landregion til å være kyst eller innland.'),
        'where': _('Steg 3 → «Kyststatus»'),
        'steps': [
            _('Klikk landregionen.'),
            _('Velg «Kyststatus»: «Automatisk», «Tving kyst» eller «Tving innland».'),
            _('Lagre utkastet.'),
        ],
        'tips': [
            _('«Tving innland» brukes når en region grenser til sjø, men flåter ikke skal komme dit.'),
            _('«Tving kyst» lager ikke en grense mot sjøen. Har regionen ingen ekte grense mot en sjøregion, får den likevel ingen flåteforbindelse. Rett heller grensen i bildet eller i steg 2.'),
            _('Valget beholdes når kyster og forbindelser beregnes på nytt.'),
        ],
        'related': ['terreng', 'forbindelser', 'hjornekontakt'],
    },
    {
        'slug': 'mal-paa-kartet', 'group': 'terrain', 'picture': 'workshop-step3',
        'title': _('Mal på kartet'),
        'easy': _('Med malingen gir du mange regioner terreng eller SC raskt: velg hva du vil male, og klikk eller dra over kartet.'),
        'where': _('Steg 3 og steg 5 → «Mal på kartet»'),
        'steps': [
            _('I steg 3 velger du «Land», «Sjø» eller «Blokkert». I steg 5 velger du «SC på» eller «SC av».'),
            _('Klikk eller dra over regionene. Hver region du treffer, endres med en gang.'),
            _('«Angre siste maling» angrer det siste strøket. Escape går tilbake til «Velg region».'),
        ],
        'tips': [
            _('Midtknappen eller «Flytt kartet» flytter fortsatt kartet mens du maler.'),
            _('Når du maler SC på, hoppes sjø, åpent land og blokkerte områder over.'),
            _('Åpent hav og åpent land velges én region om gangen.'),
        ],
        'related': ['terreng', 'forsyningssentre'],
    },
    {
        'slug': 'forbindelser', 'group': 'terrain', 'picture': 'workshop-step3',
        'title': _('Naboer og bevegelsesforbindelser'),
        'easy': _('Forbindelsene bestemmer hvor hærer og flåter kan flytte. De beregnes av seg selv fra grensene, men du kan kontrollere og rette dem.'),
        'where': _('Under kartet i steg 3: «Naboer og bevegelsesforbindelser»'),
        'steps': [
            _('Åpne panelet og velg en region på kartet eller i listen. Du ser naboene, hærforbindelsene og flåteforbindelsene.'),
            _('Naboene får farget omriss på kartet. Velg hva du vil se med «Geografiske naboer», «Hær» og «Flåte».'),
            _('Under «Korriger en direkte forbindelse» legger du til eller fjerner en forbindelse. «Til automatisk» fjerner en manuell endring igjen.'),
            _('Etter endringer i grenser eller terreng trykker du «Beregn kyster og forbindelser på nytt». Utkastet lagres først, og manuelle valg beholdes.'),
        ],
        'tips': [
            _('Forbindelsene hører til kartet og brukes av alle startoppsett.'),
            _('Regioner som bare møtes i et hjørne, får ingen forbindelse av seg selv.'),
            _('Konvoi gir ingen fast hærforbindelse over sjø. Hærer kommer over havet med konvoi i spillet.'),
            _('Har en kyst mistet kystdelen sin etter en endring, kan «Koble kystene på nytt» koble den til den nye delen når svaret er entydig.'),
            _('Konflikter må løses før kartet kan fullføres.'),
        ],
        'related': ['flatekyster', 'hjornekontakt', 'kyststatus'],
    },
    {
        'slug': 'flatekyster', 'group': 'terrain', 'picture': 'workshop-step3',
        'title': _('Separate flåtekyster'),
        'easy': _('Har en landregion kyst mot sjø på to steder som ikke henger sammen, får den to flåtekyster, som Spania med nordkyst og sørkyst. En flåte står da ved én av kystene.'),
        'where': _('Steg 3 → «Naboer og bevegelsesforbindelser» → «Kontroller spillmessige flåtekyster»'),
        'steps': [
            _('Kystdelene finnes av seg selv ut fra grensene. Hver rad i «Kontroller spillmessige flåtekyster» er en kystdel, og «Vis del» viser den på kartet.'),
            _('Gi hver flåtekyst et lesbart navn, for eksempel «Nordkysten» og «Sørkysten». Separate kyster må ha ulike navn.'),
            _('Forhåndsvis, kontroller de fargede kystdelene og godta.'),
        ],
        'tips': [
            _('En sammenhengende kyst er én flåtekyst, selv om den grenser til flere hav. Den trenger ikke eget navn.'),
            _('Øydeler av samme region kan dele én flåtekyst når det er entydig. Ekte kystskiller på samme landdel beholdes.'),
            _('Skal én flåte kunne bruke deler med ulike forbindelser, må du bekrefte det som en kartregel. Det er ment for kanaler, ikke for å skjule feil i grensene.'),
            _('Blir en region innland eller sjø, men har gamle flåtekyster, fjerner du dem med «Fjern gamle kystdefinisjoner».'),
            _('Kystnavnene kan også endres i steg 4.'),
        ],
        'related': ['kyst-paa-to-sider', 'kystnavn', 'kanaler'],
    },
    {
        'slug': 'regionnavn', 'group': 'names', 'picture': 'workshop-step4',
        'title': _('Regionnavn og navnetabellen'),
        'easy': _('I steg 4 gir du hver region et navn. Tabellen «Alle regionnavn» hjelper deg å finne navn som mangler eller er like.'),
        'where': _('Steg 4: Regionnavn'),
        'steps': [
            _('Klikk en region og skriv navnet. Du kan navngi flere regioner før du lagrer.'),
            _('Eller skriv rett i tabellen «Alle regionnavn». Enter går til neste navn, og Shift + Enter til forrige.'),
            _('Lagre med «Lagre utkast», eller bytt steg.'),
        ],
        'tips': [
            _('Tabellen merker navn som mangler, er like eller nesten like, har ekstra mellomrom eller liten forbokstav. «Bare navn som bør sjekkes» viser bare dem.'),
            _('«Rett mellomrom i alle navn» retter ekstra mellomrom i alle navnene på én gang.'),
            _('«Stavekontroll» lar nettleseren streke under ukjente ord. Stedsnavn står ofte ikke i ordlisten, så en strek betyr ikke alltid en feil.'),
            _('Navnene vises på kartet og i ordrene, så korte og tydelige navn er best.'),
        ],
        'related': ['plassering', 'kystnavn'],
    },
    {
        'slug': 'plassering', 'group': 'names', 'picture': 'workshop-step4',
        'title': _('Plassering av navn og enheter'),
        'easy': _('Navn, hærer og flåter plasseres av seg selv, men du kan flytte dem og gjøre navnene større, mindre eller skrå.'),
        'where': _('Steg 4 → «Plassering av navn, enheter og kyster»'),
        'steps': [
            _('Velg regionen. Under «Rediger» velger du hva du vil flytte: navnet, «Hær / enhet i sjø» eller «Flåte ved kyst».'),
            _('Trykk «Velg plassering på kartet» og klikk der det skal stå. Klikket flytter bare dette ene merket.'),
            _('For navn kan du også endre «Tekststørrelse» og «Rotasjon» (fra −45° til 45°).'),
            _('Lagre med «Lagre utkast».'),
        ],
        'tips': [
            _('«Tilbakestill valgt merke/navn» går tilbake til automatisk plassering.'),
            _('Hærmerker plasseres av seg selv i den romsligste delen av regionen, og flåtemerker nær riktig kyst. Egne plasseringer beholdes.'),
            _('Startoppsett og partier som allerede bruker kartet, beholder sin låste versjon.'),
        ],
        'related': ['regionnavn', 'kystnavn', 'kanaler'],
    },
    {
        'slug': 'kystnavn', 'group': 'names', 'picture': 'workshop-step4',
        'title': _('Kystnavn og å slå sammen kyster'),
        'easy': _('En region med flere flåtekyster viser kystnavnet ved flåten. Du kan gi kystene nye navn, eller slå sammen kyster som skal være én.'),
        'where': _('Steg 4 → «Slå sammen kyster», og «Rediger» → «Kystnavn»'),
        'steps': [
            _('Nytt navn: velg regionen, velg «Kystnavn» under «Rediger», endre navnet og lagre. Kystens ID, forbindelser og plassering beholdes.'),
            _('Slå sammen: velg regionen og trykk «Slå sammen kyster». Velg kystene som skal bli én, og hvilket flåtemerke som beholdes.'),
            _('Trykk «Forhåndsvis sammenslåing», kontroller og trykk «Godta sammenslåing».'),
        ],
        'tips': [
            _('Er det bare én kyst igjen i regionen, brukes regionnavnet uten eget kystnavn.'),
            _('Har regionen fortsatt flere kyster etterpå, beholdes navnet og ID-en til kysten du valgte som mål.'),
            _('Med nøyaktig to kyster kan du i stedet koble dem med en kanal.'),
        ],
        'related': ['flatekyster', 'kanaler', 'kyst-paa-to-sider'],
    },
    {
        'slug': 'kanaler', 'group': 'names', 'picture': 'workshop-step4',
        'title': _('Kanaler'),
        'easy': _('En kanal lar en flåte seile gjennom en landregion fra den ene kysten til den andre, som Kiel på det klassiske kartet. Kanalen tegnes på kartet.'),
        'where': _('Steg 4 → «Lag kanal mellom to kyster»'),
        'steps': [
            _('Velg regionen. Den må ha nøyaktig to kyster.'),
            _('Trykk «Lag kanal mellom to kyster». Kontroller at begge kystene er valgt og at «Koble de to kystene med en kanal» er krysset av.'),
            _('Forhåndsvis, kontroller og godta.'),
            _('Velg «Kanal» under «Rediger» og dra de runde punktene dit kanalen skal gå. Klikk på kanalen for å legge til et knekkpunkt, og dobbeltklikk på et knekkpunkt for å fjerne det.'),
            _('Lagre med «Lagre utkast».'),
        ],
        'tips': [
            _('Begge kystsidene beholder alle bevegelsene sine. En flåte kan seile inn på den ene siden og ut på den andre.'),
            _('Endene bør ligge ved hver sin kyst. Er en del av kanalen rød, går den utenfor regionen. Flytt punktene til hele kanalen ligger over regionen.'),
            _('Med tastaturet: Tab går til et punkt, piltastene flytter det (Shift flytter lenger), og Delete fjerner et knekkpunkt.'),
            _('En kanal passer når vannet ikke er tegnet gjennom regionen, som ved Kiel. Går et sund med vann gjennom regionen, som ved Konstantinopel, passer en amfibisk region bedre.'),
        ],
        'related': ['kanalby', 'amfibisk', 'kystnavn'],
    },
    {
        'slug': 'forsyningssentre', 'group': 'centres', 'picture': 'workshop-step5',
        'title': _('Forsyningssentre (SC)'),
        'easy': _('Forsyningssentrene bestemmer hvor mange enheter landene kan ha, og hvor mange som trengs for å vinne.'),
        'where': _('Steg 5: Forsyningssentre'),
        'steps': [
            _('Velg en land- eller kystregion og huk av for «Forsyningssenter».'),
            _('Dra merket dit det skal stå, eller trykk «Velg plassering på kartet» og klikk. Et valgt merke kan også flyttes med piltastene.'),
            _('Lagre utkastet.'),
        ],
        'tips': [
            _('SC kan bare ligge på land, ikke i sjø eller i hull.'),
            _('Med «Mal på kartet» slår du SC av og på for mange regioner raskt.'),
            _('Det klassiske kartet har 34 SC, og man trenger 18 for å vinne. Partiet viser alltid hvor mange som trengs.'),
            _('Hvilke SC som er hjemmesentre for hvert land, velger du i startoppsettet.'),
        ],
        'related': ['mal-paa-kartet', 'startoppsett'],
    },
    {
        'slug': 'kontroll', 'group': 'centres', 'picture': 'workshop-step6',
        'title': _('Kontroller og fullfør kartet'),
        'easy': _('Kontrollen finner feil som må rettes før kartet kan brukes, og advarsler som du kan se bort fra hvis de er med vilje.'),
        'where': _('Steg 6: Kontroller kartet'),
        'steps': [
            _('Trykk «Kontroller kart».'),
            _('Klikk en feil eller «Vis på kartet» for å se hvor den er, og rett den i riktig steg.'),
            _('Se over «Forslag til spillmessige kyster». De lagres når du fullfører.'),
            _('Når det ikke er flere feil, trykker du «Fullfør kart».'),
        ],
        'tips': [
            _('Kontrollen ser på spillbart område, regionflater og forbindelser. Den endrer ikke kartet.'),
            _('Vanlige advarsler er en øy uten hærforbindelse, eller kystdeler som deler én kyst. De hindrer ikke at kartet fullføres.'),
            _('Et ferdig kart trenger ingen land eller startenheter. Etterpå kan du publisere kartet eller trykke «Lag startoppsett».'),
        ],
        'related': ['startoppsett', 'versjoner'],
    },
    {
        'slug': 'startoppsett', 'group': 'after', 'picture': None,
        'title': _('Startoppsett'),
        'easy': _('Startoppsettet legger land, farger, hjemmesentre og startenheter på kartet. Ett kart kan ha flere startoppsett, for eksempel ett for sju spillere og ett for fire.'),
        'where': _('Etter steg 6 → «Lag startoppsett»'),
        'steps': [
            _('Legg til landene og gi dem navn og farge. Hvert land gir én spillerplass.'),
            _('Velg et land og klikk regioner på kartet. Med valget «tildele alt» gir ett klikk regionen territorium, startsenter og hjemmesenter samtidig.'),
            _('Rett enkeltvalg ved behov: territorium, startsenter og hjemmesenter kan settes hver for seg.'),
            _('Plasser startenhetene, hær eller flåte. Den som oppretter et parti, kan likevel la spillerne velge hær eller flåte selv på de samme stedene.'),
            _('Den gule boksen viser hva som mangler. Når den er borte, kan du publisere oppsettet og bruke det i et parti.'),
        ],
        'tips': [
            _('Hjemmesentre er SC der landet kan bygge. De trenger ikke ha samme eier som territoriet.'),
            _('Flere land kan ha samme hjemmesenter: velg regionen og åpne «Del hjemmesenteret med flere land». Et land kan bare bygge der når det selv eier senteret og ingen står der.'),
            _('Hvert spillbart land trenger minst ett hjemmesenter og ett startsenter, og minst én startenhet hvis oppsettet bruker ferdige enheter.'),
            _('Oppsettet kan få et eget navn øverst på siden.'),
            _('Med «Bruk i 5D Diplomacy» laster du ned kartet til et annet gratis spill, der enhetene også kan flytte i tid. Vil du bruke et offisielt kart der, trykker du «Kopier og tilpass» på startoppsettet først.'),
            _('Med «Bruk i DiplomacyGM» laster du ned kartet til en gratis bot som styrer hele partier på en Discord-server.'),
        ],
        'related': ['balanse', 'versjoner', 'forsyningssentre'],
    },
    {
        'slug': 'balanse', 'group': 'after', 'picture': None,
        'title': _('Balanse og farger'),
        'easy': _('«Balanse og farger» i startoppsettet gir råd om hvor rettferdig oppsettet er, og kan foreslå farger som er lette å skille.'),
        'where': _('Startoppsettet → «Balanse og farger»'),
        'steps': [
            _('Åpne «Balanse og farger» i startoppsettet.'),
            _('Les rådene og tabellen. De er råd, ikke krav.'),
            _('Trykk «Foreslå farger» for å gi hvert land en farge som skiller seg tydelig fra landene i nærheten. Du kan endre fargene etterpå.'),
        ],
        'tips': [
            _('Hvert land bør ha minst to nøytrale SC innen to trekk.'),
            _('Hjemmesentrene til to land bør helst ikke grense til hverandre.'),
            _('Land som møtes tidlig, bør ha farger som er lette å skille.'),
        ],
        'related': ['startoppsett'],
    },
    {
        'slug': 'versjoner', 'group': 'after', 'picture': None,
        'title': _('Utkast, versjoner og publisering'),
        'easy': _('Kartet lagres som et utkast mens du jobber. Når du fullfører det, blir det en ferdig versjon som kan publiseres og brukes i partier.'),
        'where': _('Kartverkstedet'),
        'steps': [
            _('«+ Nytt kart» lager et nytt, privat kart. Navnet endrer du med «Endre navn» når som helst.'),
            _('Utkastet lagres når du bytter steg eller trykker «Lagre utkast». Du kan gå fram og tilbake mellom stegene så mye du vil.'),
            _('«Fullfør kart» i steg 6 lager en ferdig versjon. Den kan du publisere i katalogen, så andre også kan bruke den.'),
            _('«Last ned kartpakke» lagrer kartet og startoppsettene dine som en fil, for eksempel som en sikkerhetskopi.'),
            _('«Slett kart» fjerner kartet. Er kartet fullført, eller har det startoppsett, flyttes det til arkivet i stedet, og du kan hente det tilbake når som helst.'),
        ],
        'tips': [
            _('Nye kart er private. Du bestemmer selv om en versjon skal publiseres.'),
            _('Når et parti starter, låses en kopi av kartet og startoppsettet. Senere endringer påvirker aldri partier som er i gang.'),
            _('Har du forbedret kartet, flytter «Bytt kartversjon» i startoppsettet oppsettet over til den nye versjonen. Siden viser hva som beholdes og hva som faller bort før noe lagres.'),
            _('Et publisert kart eller oppsett må publiseres på nytt for at andre skal få den nye versjonen.'),
        ],
        'related': ['kontroll', 'startoppsett', 'endre-brukt-kart'],
    },
    {
        'slug': 'kyst-paa-to-sider', 'group': 'situations', 'picture': None,
        'title': _('En region med kyst på to sider'),
        'easy': _('Spania, St. Petersburg og Bulgaria har to kyster på det klassiske kartet. En flåte står ved den ene kysten og kan bare flytte langs den.'),
        'where': '',
        'steps': [
            _('Tegn regionen som én region i bildet. Kysten på hver side må ligge mot sjø, med land imellom som skiller kystene.'),
            _('I steg 3 finner kartverkstedet de to kystdelene selv. Åpne «Naboer og bevegelsesforbindelser» og «Kontroller spillmessige flåtekyster».'),
            _('Gi kystene navn, for eksempel «Nordkysten» og «Sørkysten», og godta.'),
            _('Kontroller i steg 4 at flåtemerket for hver kyst står på riktig side.'),
        ],
        'tips': [
            _('Henger kysten sammen rundt en odde, er den én kyst, selv om den grenser til flere hav.'),
            _('En hær i regionen bryr seg ikke om kystene.'),
        ],
        'related': ['flatekyster', 'kystnavn', 'plassering'],
    },
    {
        'slug': 'kanalby', 'group': 'situations', 'picture': None,
        'title': _('En by med kanal, som Kiel'),
        'easy': _('Kiel og Konstantinopel lar flåter seile fra det ene havet til det andre gjennom regionen. Havene på hver side er likevel ikke naboer.'),
        'where': '',
        'steps': [
            _('Er det ikke tegnet vann gjennom regionen, som ved Kiel: gi regionen to kyster og koble dem med «Lag kanal mellom to kyster» i steg 4. Dra punktene så kanalen går der du vil.'),
            _('Går det et sund med vann gjennom regionen, som ved Konstantinopel: slå landet og sjøstykket sammen til en amfibisk region i steg 2.'),
            _('Kontroller i steg 3, under «Naboer og bevegelsesforbindelser», at havene på hver side ikke er naboer, og at regionen grenser til begge.'),
        ],
        'tips': [
            _('En flåte i regionen kan flytte til begge havene.'),
        ],
        'related': ['kanaler', 'amfibisk', 'sund'],
    },
    {
        'slug': 'sund', 'group': 'situations', 'picture': None,
        'title': _('To hav som ikke skal være naboer'),
        'easy': _('Er et sund tegnet som vann mellom to hav, blir havene naboer, og flåter kan seile rett gjennom. På det klassiske kartet ligger Danmark mellom Østersjøen og Skagerrak, så de er ikke naboer.'),
        'where': '',
        'steps': [
            _('I steg 2: skal bare en del av havet høre til landet, deler du havet med «Del regionen i to», så sundet blir en egen bit.'),
            _('Velg landregionen og sjøbiten, og velg «Slå sammen land og sjø til én amfibisk region (vannet vises fortsatt)».'),
            _('Godta, og kontroller forbindelsene i steg 3.'),
        ],
        'tips': [
            _('Nå er havene bare forbundet gjennom landregionen. En flåte må gå inn i regionen og ut igjen.'),
            _('Brukes kartet allerede i et startoppsett, flytter du oppsettet til den nye versjonen med «Bytt kartversjon».'),
        ],
        'related': ['amfibisk', 'del-i-to', 'kanalby'],
    },
    {
        'slug': 'oy-til-land', 'group': 'situations', 'picture': None,
        'title': _('En øy som hører til en region på land'),
        'easy': _('Noen ganger skal en liten øy høre til en region på fastlandet, så den ikke blir en egen region.'),
        'where': '',
        'steps': [
            _('I steg 2: slå på «Velg flere», og velg øya og landregionen.'),
            _('Åpne regionredigeringen og velg «Knytt sammen separate deler (for eksempel en øy og fastlandet)».'),
            _('Velg landregionen som målregion, og godta.'),
        ],
        'tips': [
            _('Øya og landet må ha samme terreng. Sett begge til land i steg 3 først hvis de ikke har det.'),
            _('Den nye regionen har flere deler. En flåte står ved den kysten den plasseres ved, og kommer ikke av seg selv mellom alle delene.'),
        ],
        'related': ['oyer', 'flatekyster'],
    },
    {
        'slug': 'smaa-oyer', 'group': 'situations', 'picture': None,
        'title': _('Små øyer og flekker som ikke skal være med'),
        'easy': _('Små øyer og flekker i bildet kan bli egne regioner eller ufordelte områder. Du fjerner dem i steg 2.'),
        'where': '',
        'steps': [
            _('En liten øy som ble en region: velg den og velg «Fjern øya og fyll med sjø».'),
            _('Skraverte flekker: velg «Ufordelte områder», dra en ramme rundt dem og velg «Kombiner med omkringliggende territorium».'),
            _('Mange små flater: øk «Minste regionstørrelse» i steg 1 og lag en ny forhåndsvisning, før du har gjort mye arbeid i de andre stegene.'),
        ],
        'tips': [
        ],
        'related': ['oyer', 'ufordelte', 'gjenkjenning'],
    },
    {
        'slug': 'ufremkommelig', 'group': 'situations', 'picture': None,
        'title': _('Fjell, ørken eller nøytralt land som ingen kan gå gjennom'),
        'easy': _('Sveits på det klassiske kartet kan ingen gå inn i. Et slikt område gjør du blokkert.'),
        'where': '',
        'steps': [
            _('I steg 3: klikk regionen og velg «Blokkert / utilgjengelig».'),
            _('Har regionen SC, må du fjerne det, eller godta hvordan det løses når du lagrer.'),
        ],
        'tips': [
            _('Området vises på kartet, men gir ingen forbindelse mellom naboene på hver side.'),
            _('Flere blokkerte regioner kan slås sammen til én i steg 2.'),
        ],
        'related': ['terreng'],
    },
    {
        'slug': 'innsjo', 'group': 'situations', 'picture': None,
        'title': _('Innsjøer'),
        'easy': _('En innsjø i bildet blir en egen region. Du velger om den skal være sjø, blokkert eller en del av landet rundt.'),
        'where': '',
        'steps': [
            _('Skal flåter kunne bruke den, setter du den til sjø i steg 3. Landet rundt blir kyst.'),
            _('Skal ingen kunne gå inn i den, setter du den til blokkert.'),
            _('Skal den ikke spille noen rolle, slår du den sammen med landet rundt i steg 2. Vil du at vannet fortsatt skal vises, bruker du en amfibisk region.'),
        ],
        'tips': [
            _('En flåte når innsjøen bare fra kysten rundt den, ikke fra havet.'),
        ],
        'related': ['terreng', 'amfibisk'],
    },
    {
        'slug': 'hjornekontakt', 'group': 'situations', 'picture': None,
        'title': _('Regioner som bare møtes i et hjørne'),
        'easy': _('Regioner som bare berører hverandre i ett punkt, blir ikke naboer, og en region som bare berører havet i et hjørne, blir ikke kyst.'),
        'where': '',
        'steps': [
            _('Skal de være naboer, legger du til forbindelsen under «Korriger en direkte forbindelse» i steg 3.'),
            _('Skal en region ha kyst, må grensen mot sjøen være en strekning, ikke et punkt. Rett grensen i bildet, eller overfør en del i steg 2.'),
        ],
        'tips': [
            _('Manuelle forbindelser beholdes når forbindelsene beregnes på nytt.'),
        ],
        'related': ['forbindelser', 'kyststatus'],
    },
    {
        'slug': 'tekst-i-bildet', 'group': 'situations', 'picture': None,
        'title': _('Navn og symboler i bildet ble til grenser'),
        'easy': _('Alt som er mørkt i bildet, leses som grenser. Tekst, tall og symboler kan derfor dele opp regioner eller lage mange små flater.'),
        'where': '',
        'steps': [
            _('Best: fjern teksten fra bildet og last det opp på nytt i steg 1, før du har gjort mye arbeid i de andre stegene.'),
            _('Ellers slår du sammen bitene i steg 2 med «Slå sammen de valgte regionene til én».'),
            _('Små skraverte flater der bokstavene sto, fordeler du med «Ufordelte områder» og «Kombiner med omkringliggende territorium».'),
        ],
        'tips': [
        ],
        'related': ['kartbilde', 'slaa-sammen', 'ufordelte'],
    },
    {
        'slug': 'manglende-grense', 'group': 'situations', 'picture': None,
        'title': _('To regioner ble til én'),
        'easy': _('Har en grensestrek en liten åpning, flyter to regioner sammen til én.'),
        'where': '',
        'steps': [
            _('I steg 2: velg regionen og velg «Del regionen i to (tegn en delelinje)».'),
            _('Klikk punkter langs der grensen skulle gått, og godta.'),
            _('Gi den nye delen et navn i steg 4, og terreng i steg 3 om det trengs.'),
        ],
        'tips': [
            _('Er det mange slike feil, går det raskere å lukke strekene i bildet og laste det opp på nytt.'),
            _('Er strekene lyse eller tynne, kan det hjelpe å øke «Mørkhetsgrense» i steg 1.'),
        ],
        'related': ['del-i-to', 'kartbilde', 'gjenkjenning'],
    },
    {
        'slug': 'stort-hav', 'group': 'situations', 'picture': None,
        'title': _('Et stort hav med plass til mange flåter'),
        'easy': _('Et stort hav kan være for stort til å være én region med plass til én flåte. Du kan dele det opp, eller gjøre det til et åpent hav.'),
        'where': '',
        'steps': [
            _('Del havet i flere regioner med «Del regionen i to» i steg 2. Da gjelder de vanlige reglene.'),
            _('Eller velg «Åpent hav – flere nummererte sirkler» i steg 3, og velg antall sirkler. Hver sirkel holder én flåte.'),
        ],
        'tips': [
        ],
        'related': ['aapent-hav-land', 'del-i-to'],
    },
    {
        'slug': 'endre-brukt-kart', 'group': 'situations', 'picture': None,
        'title': _('Endre et kart som allerede brukes'),
        'easy': _('Du kan rette et kart når som helst. Partier som allerede er opprettet, beholder sin egen versjon og endres aldri.'),
        'where': '',
        'steps': [
            _('Rett kartet og fullfør det i steg 6. Da blir det en ny ferdig versjon.'),
            _('Åpne startoppsettet og trykk «Bytt kartversjon». Velg den nye versjonen og se hva som beholdes og hva som faller bort.'),
            _('Er kartet eller oppsettet publisert, publiserer du det på nytt.'),
        ],
        'tips': [
            _('«Bytt kartversjon» følger regionenes ID-er. Når du deler eller slår sammen regioner, beholder regionen med den gamle ID-en land, SC og enheter.'),
            _('Laster du opp et nytt bilde i steg 1, får alle regionene nye ID-er, og det meste faller bort.'),
        ],
        'related': ['versjoner', 'startoppsett'],
    },
]


def tool(slug):
    return next((item for item in TOOLS if item["slug"] == slug), None)


def neighbours(slug):
    slugs = [item["slug"] for item in TOOLS]
    index = slugs.index(slug)
    return (TOOLS[index - 1] if index > 0 else None, TOOLS[index + 1] if index + 1 < len(slugs) else None)


def grouped():
    return [(key, label, [item for item in TOOLS if item["group"] == key]) for key, label in GROUPS]
