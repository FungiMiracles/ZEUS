"""30 Nov 2026: powiadomienia systemowe prowadzą do właściwego ekranu (wcześniej nierozpoznane — panel obrony)."""
import unittest
from game.forum import system_target

POWER, WAR = '/game/infrastruktura?tab=power', '/game/panel-wojenny'


class NotificationTargetTests(unittest.TestCase):
    def check(self, cases):
        for text, target in cases:
            with self.subTest(text=text):
                self.assertEqual(system_target(text), target)

    def test_energy(self):
        self.check([
            ('Deficyt energii — wyłączono, aby zbilansować sieć: produkcja w fabrykach: Fabryka chipów #3.', POWER),
            ('Produkcja energii wystarcza — wznowiono pracę: lotniska: Port lotniczy X.', POWER),
            ('Fabryka chipów #3: produkcja została wstrzymana — brak energii w sieci (deficyt energii).', POWER),
            ('Elektrownia węglowa #4: produkcja energii została wstrzymana — brak paliwa lub uszkodzenie.', POWER),
            ('Fabryka chipów #3: produkcja została wstrzymana — brak surowców lub uszkodzenie.', '/game/infrastruktura?tab=factories'),
        ])

    def test_war(self):
        self.check([
            ('Wtargnięcie: armia państwa Nopalia wkroczyła na nasze terytorium (100 żołnierzy). Cel: Baza 1.', WAR),
            ('Państwo Nopalia przeprowadziło atak na cel: Baza 1.', WAR),
            ('Zakończono nasz atak na cel: Baza 2 (Nopalia). Liczba pocisków: 3.', WAR),
            ('Bitwa o Baza 1: atak Nopalia (siła 10) vs obrona Ozilandia (siła 12). Obrona wygrała.', WAR),
            ('Bitwa w marszu (Baza 1): przechwycenie przez Ozilandia (siła 4) vs armia Nopalia (siła 3).', WAR),
            ('Region Farlegon jest okupowany przez Nopalia. Bez odbicia w ciągu 30 dni Entendy okupant może go anektować.', WAR),
            ('Desant: Okręt 1 dotarł do wybrzeża.', WAR),
        ])

    def test_rail_and_unknown(self):
        self.check([
            ('Kolej: Nopalia proponuje wspólną budowę linii A – B.', '/game/infrastruktura?tab=communication'),
            ('Kolej: Linia A – B: współfinansowanie zaakceptowane, budowa trwa 3 dni Entendy.', '/game/infrastruktura?tab=communication'),
            ('Lotnisko: Port lotniczy X zostało zniszczone w ataku.', '/game/infrastruktura?tab=air'),
            ('Pożyczka: spłacono ratę.', None),
            ('Coś zupełnie innego.', None),
        ])
