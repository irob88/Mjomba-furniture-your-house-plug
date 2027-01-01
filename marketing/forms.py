from django import forms

from store.models import ProductImage

from .drafts import ANGLES
from .models import CHANNEL_CHOICES, ContentItem, MarketingSettings
from .services import advertised


class NewPostsForm(forms.Form):
    products = forms.ModelMultipleChoiceField(
        queryset=None, required=False, widget=forms.CheckboxSelectMultiple, label='Products')
    channels = forms.MultipleChoiceField(
        choices=CHANNEL_CHOICES, widget=forms.CheckboxSelectMultiple, label='Where will you post?',
        error_messages={'required': 'Choose at least one place to post.'})
    angle = forms.ChoiceField(
        choices=[*ANGLES, ('', 'Leave it empty, I will write it')], required=False, label='What should it talk about?')
    campaign = forms.CharField(max_length=100, required=False, label='Campaign name (optional)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['products'].queryset = advertised().filter(status='available')

    def clean(self):
        data = super().clean()
        if max(1, len(data.get('products') or [])) * len(data.get('channels') or []) > 30:
            raise forms.ValidationError('That makes more than 30 posts at once. Choose fewer products or places.')
        return data


class ContentForm(forms.ModelForm):
    class Meta:
        model = ContentItem
        fields = ('caption', 'photo', 'publish_at', 'campaign')
        labels = {'photo': 'Photo'}
        help_texts = {'photo': ''}
        widgets = {
            'caption': forms.Textarea(attrs={'rows': 12, 'data-count': 'true'}),
            'publish_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        photos = ProductImage.objects.filter(product=self.instance.product_id) if self.instance.product_id else None
        if photos:
            self.fields['photo'].queryset = photos
            self.fields['photo'].empty_label = 'Main photo'
            numbers = {p.pk: n for n, p in enumerate(photos, 1)}
            self.fields['photo'].label_from_instance = lambda p: f'Extra photo {numbers[p.pk]}'
        else:
            del self.fields['photo']

    def clean_caption(self):
        return self.cleaned_data['caption'].replace('\r\n', '\n')


class SettingsForm(forms.ModelForm):
    class Meta:
        model = MarketingSettings
        fields = '__all__'
        widgets = {k: forms.Textarea(attrs={'rows': 3}) for k in ('tone', 'delivery_rules', 'payment_rules')}

    def clean(self):
        data = super().clean()
        for name in ('delivery', 'payment'):
            if data.get(f'{name}_confirmed') and not (data.get(f'{name}_rules') or '').strip():
                self.add_error(f'{name}_rules', 'Write the rules before you confirm them.')
        return data


class SheetForm(forms.Form):
    sheet = forms.FileField(label='Your sheet, saved as CSV', widget=forms.FileInput(attrs={'accept': '.csv,text/csv'}))


class PostedForm(forms.Form):
    link = forms.URLField(
        label='Link to the post (optional)', required=False, max_length=500, assume_scheme='https')
