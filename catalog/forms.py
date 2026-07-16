from django import forms

from .models import Collection, Lens


class LensForm(forms.ModelForm):
    class Meta:
        model = Lens
        fields = ["name", "slug", "description"]


class CollectionForm(forms.ModelForm):
    class Meta:
        model = Collection
        fields = ["lens", "name", "slug", "description"]
