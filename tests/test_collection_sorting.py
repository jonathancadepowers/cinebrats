"""Sort keys for collection names — catalog.sorting.

Two rules the raw name cannot express: a leading article is not part of the
name, and an Auteur collection is a person who files by family name.
"""

import pytest

from catalog.sorting import collection_sort_key, person_sort_key


class TestLeadingArticles:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("The Award Winners", "award winners"),
            ("A Better Canon", "better canon"),
            ("An Evening of Noir", "evening of noir"),
            ("Les Enfants du Paradis", "enfants du paradis"),
            ("Il Cinema Italiano", "cinema italiano"),
            ("Der Neue Film", "neue film"),
            ("French New Wave", "french new wave"),
        ],
    )
    def test_the_article_is_set_aside(self, name, expected):
        assert collection_sort_key(name, "movements") == expected

    def test_a_one_word_name_is_never_reduced_to_nothing(self):
        """ "The" alone is the whole name — stripping it would key on "", which
        would file every such collection together at the top."""
        assert collection_sort_key("The", "lists") == "the"

    def test_an_article_inside_the_name_stays(self):
        assert collection_sort_key("Beyond the Greatest 250", "lists") == (
            "beyond the greatest 250"
        )

    def test_accents_fold_so_they_file_where_a_reader_looks(self):
        assert collection_sort_key("Éclair Noir", "movements") == "eclair noir"


class TestAuteursFileByFamilyName:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Martin Scorsese", "scorsese martin"),
            ("Agnès Varda", "varda agnes"),
            ("Pedro Almodóvar", "almodovar pedro"),
            ("David O. Russell", "russell david o."),
            ("Jean-Luc Godard", "godard jean-luc"),
            ("Joel and Ethan Coen", "coen joel and ethan"),
            ("Yasujirō Ozu", "ozu yasujiro"),
        ],
    )
    def test_the_surname_leads(self, name, expected):
        assert person_sort_key(name) == expected

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Lars von Trier", "von trier lars"),
            ("Gus Van Sant", "van sant gus"),
        ],
    )
    def test_a_particle_travels_with_the_surname(self, name, expected):
        assert person_sort_key(name) == expected

    def test_a_suffix_is_not_the_family_name(self):
        """ "Jr." must not lead the key — the surname does, and the suffix
        trails with the rest of the name."""
        assert person_sort_key("Robert Downey Jr.") == "downey robert jr."

    @pytest.mark.parametrize("name", ["Bong Joon Ho", "Wong Kar-wai"])
    def test_a_family_name_first_auteur_is_listed_not_guessed(self, name):
        """Nothing in the string says the family name comes first, so these are
        named outright in catalog.sorting."""
        family = name.split()[0].lower()
        assert person_sort_key(name).startswith(family)

    def test_a_single_name_is_left_as_written(self):
        assert person_sort_key("Kurosawa") == "kurosawa"


class TestTheTwoRulesDoNotCross:
    def test_only_auteurs_file_by_family_name(self):
        """ "New Hollywood" is a movement, not a person — it must not be read as
        a first name plus a surname."""
        assert collection_sort_key("New Hollywood", "movements") == "new hollywood"
        assert collection_sort_key("New Hollywood", "auteurs") == "hollywood new"

    def test_an_auteur_surnamed_with_a_particle_keeps_it(self):
        """The article list holds "de" and "van"; an auteur must never have one
        stripped off the front of their surname."""
        assert collection_sort_key("Lars von Trier", "auteurs") == "von trier lars"


class TestTheOrderThatComesOut:
    def test_a_lens_run_reads_the_way_a_reader_scans_it(self):
        names = [
            "Woody Allen",
            "Pedro Almodóvar",
            "Robert Altman",
            "Paul Thomas Anderson",
            "Wes Anderson",
            "Chantal Akerman",
            "Lars von Trier",
        ]
        ordered = sorted(names, key=lambda n: collection_sort_key(n, "auteurs"))
        assert ordered == [
            "Chantal Akerman",
            "Woody Allen",
            "Pedro Almodóvar",
            "Robert Altman",
            "Paul Thomas Anderson",
            "Wes Anderson",
            "Lars von Trier",
        ]
