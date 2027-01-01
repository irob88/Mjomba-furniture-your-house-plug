from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.db import transaction

from . import services, throttle
from .models import Category, CustomerProfile, Product, ProductImage, SellerProfile, SellerReport, ShopSettings
from .photos import clean_photo, clean_video

User = get_user_model()
MAX_EXTRA = 6


class PhoneField(forms.CharField):
    widget = forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel', 'placeholder': '0712 345 678'})

    def clean(self, value):
        value = super().clean(value)
        if not value:
            return ''
        phone = services.normalise_phone(value)
        if not phone:
            raise ValidationError('Enter a Kenyan phone number, for example 0712 345 678.')
        return phone


class LoginForm(AuthenticationForm):
    """Ten wrong passwords for one name from one place means a 15 minute wait."""

    def clean(self):
        name = self.cleaned_data.get('username', '')
        who = f'{name}|{throttle.client_ip(self.request)}'
        if throttle.blocked('login', who, 10) or throttle.blocked('login-name', name, 50):
            raise ValidationError('Too many wrong attempts. Wait 15 minutes, or reset your password.')
        try:
            data = super().clean()
        except ValidationError:
            throttle.count('login', who, 900)
            throttle.count('login-name', name, 900)
            raise
        throttle.clear('login', who)
        return data


class SignupForm(UserCreationForm):
    first_name = forms.CharField(label='Your name', max_length=150,
                                 widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    email = forms.EmailField(help_text='Used only to reset your password.')
    phone_number = PhoneField(label='Phone number', max_length=20)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('first_name', 'username', 'email')

    field_order = ('first_name', 'username', 'email', 'phone_number', 'password1', 'password2')

    def clean_email(self):
        email = self.cleaned_data['email'].lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError('An account with this email already exists. Log in instead.')
        return email

    def clean_phone_number(self):
        phone = self.cleaned_data['phone_number']
        if CustomerProfile.objects.filter(phone_number=phone).exists():
            raise ValidationError('An account with this phone number already exists.')
        return phone

    @transaction.atomic
    def save(self, commit=True):
        user = super().save()
        CustomerProfile.objects.update_or_create(
            user=user, defaults={'phone_number': self.cleaned_data['phone_number']})
        return user


class SellerForm(forms.ModelForm):
    phone_number = PhoneField(label='Business phone', max_length=20)

    class Meta:
        model = SellerProfile
        fields = ('business_name', 'phone_number', 'location')


class SellerSignupForm(SignupForm):
    business_name = forms.CharField(max_length=150)
    location = forms.CharField(label='Where your furniture is', max_length=100, initial='Nairobi')

    field_order = ('business_name', 'location') + SignupForm.field_order

    @transaction.atomic
    def save(self, commit=True):
        user = super().save()
        SellerProfile.objects.create(
            user=user, business_name=self.cleaned_data['business_name'],
            phone_number=self.cleaned_data['phone_number'], location=self.cleaned_data['location'])
        return user


class CheckoutForm(forms.Form):
    name = forms.CharField(label='Your name', max_length=150,
                           widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    phone = PhoneField(label='Phone number', max_length=20)
    location = forms.CharField(label='Delivery location', max_length=200,
                               widget=forms.TextInput(attrs={'placeholder': 'e.g. Kahawa West'}))
    referral = forms.CharField(label='Who referred you? (optional)', max_length=20, required=False,
                               help_text='Their phone number or referral code.')
    note = forms.CharField(label='Anything we should know? (optional)', max_length=500, required=False,
                           widget=forms.Textarea(attrs={'rows': 2}))


class ReportForm(forms.ModelForm):
    phone = PhoneField(label='Your phone number (optional)', max_length=20, required=False,
                       help_text='Only if you are happy for us to call you about this.')

    class Meta:
        model = SellerReport
        fields = ('reason', 'details', 'phone')
        widgets = {'details': forms.Textarea(attrs={'rows': 4})}


class ManyFilesInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class ManyPhotosField(forms.FileField):
    def __init__(self, **kwargs):
        super().__init__(widget=ManyFilesInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}), **kwargs)

    def clean(self, data, initial=None):
        files = [f for f in (data if isinstance(data, (list, tuple)) else [data]) if f]
        if len(files) > MAX_EXTRA:
            raise ValidationError(f'Add at most {MAX_EXTRA} extra photos.')
        return [clean_photo(super(ManyPhotosField, self).clean(f, None)) for f in files]


class ProductForm(forms.ModelForm):
    """Shared photo handling. Use one of the two forms below."""

    main_photo = forms.FileField(
        label='Main photo', required=False,
        widget=forms.FileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}))
    more_photos = ManyPhotosField(label=f'More photos (up to {MAX_EXTRA})', required=False)
    video_file = forms.FileField(
        label='Video (optional)', required=False,
        help_text='Up to 50 MB, about 30 seconds. Film it somewhere you are happy for buyers to see.',
        widget=forms.FileInput(attrs={'accept': 'video/mp4,video/quicktime,video/webm'}))
    remove_video = forms.BooleanField(label='Remove the current video', required=False)
    remove_photos = forms.ModelMultipleChoiceField(
        queryset=ProductImage.objects.none(), required=False, label='Remove extra photos',
        widget=forms.CheckboxSelectMultiple)

    field_order = ('main_photo', 'more_photos', 'remove_photos', 'video_file', 'remove_video')

    class Meta:
        model = Product
        fields = ('name', 'category', 'description', 'price', 'quantity', 'condition',
                  'availability_type', 'location')
        labels = {'name': 'What is it?', 'price': 'Selling price (KSh)', 'quantity': 'How many do you have?',
                  'availability_type': 'Availability', 'location': 'Where is it now?'}
        widgets = {'description': forms.Textarea(attrs={'rows': 5})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['remove_photos'].queryset = self.instance.extra_images.all()
            self.fields['main_photo'].label = 'Change the main photo'
        if not self.instance.video:
            del self.fields['remove_video']

    def clean_main_photo(self):
        upload = self.cleaned_data.get('main_photo')
        if upload:
            return clean_photo(upload)
        if not self.instance.image:
            raise ValidationError('Add a photo. Furniture without one rarely sells.')
        return None

    def clean_video_file(self):
        upload = self.cleaned_data.get('video_file')
        return clean_video(upload) if upload else None

    def clean_quantity(self):
        quantity = self.cleaned_data['quantity']
        if quantity < self.instance.reserved_quantity:
            raise ValidationError(f'{self.instance.reserved_quantity} are held for confirmed orders.')
        return quantity

    def clean(self):
        data = super().clean()
        if self.instance.pk:
            kept = self.instance.extra_images.count() - len(data.get('remove_photos') or [])
            if kept + len(data.get('more_photos') or []) > MAX_EXTRA:
                self.add_error('more_photos', f'A product can have {MAX_EXTRA} extra photos. Remove some first.')
        return data

    @transaction.atomic
    def save(self, commit=True):
        product = super().save(commit=False)
        if self.cleaned_data.get('main_photo'):
            large, small = self.cleaned_data['main_photo']
            product.image.save(large.name, large, save=False)
            product.thumbnail.save(small.name, small, save=False)
        if self.cleaned_data.get('video_file'):
            product.video.save(self.cleaned_data['video_file'].name, self.cleaned_data['video_file'], save=False)
        elif self.cleaned_data.get('remove_video'):
            product.video = ''
        product.save()
        for old in self.cleaned_data.get('remove_photos') or []:
            old.delete()
        for large, _ in self.cleaned_data.get('more_photos') or []:
            ProductImage(product=product).image.save(large.name, large, save=True)
        return product


class SellerProductForm(ProductForm):
    """Outside sellers sell second-hand items they already have, so neither is a question."""

    class Meta(ProductForm.Meta):
        fields = tuple(f for f in ProductForm.Meta.fields
                       if f not in ('condition', 'availability_type')) + ('ownership',)
        labels = {**ProductForm.Meta.labels, 'ownership': 'How do you want to sell it?'}

    def __init__(self, *args, seller, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.seller = seller
        self.instance.condition = 'second-hand'
        self.instance.availability_type = 'ready-stock'
        self.fields['ownership'].choices = [
            ('external-online', 'Online - it stays with me until it sells'),
            ('consignment', 'Consignment - I bring it to Mjomba')]
        self.fields['ownership'].initial = 'external-online'
        if not self.instance.pk:
            self.fields['location'].initial = seller.location


class StaffProductForm(ProductForm):
    class Meta(ProductForm.Meta):
        fields = ProductForm.Meta.fields + (
            'sku', 'dimensions', 'material', 'colour', 'ownership', 'seller', 'status', 'is_popular')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['seller'].required = False
        self.fields['seller'].help_text = 'Only for external sellers\' furniture.'
        # Listing approval and payment have their own buttons, with their own rules.
        # Staff can take a product down here, but not skip those steps.
        allowed = ['available', 'sold', 'inactive', 'archived']
        if self.instance.pk and self.instance.status not in allowed:
            allowed.append(self.instance.status)
        self.fields['status'].choices = [c for c in Product.STATUS_CHOICES if c[0] in allowed]

    def clean(self):
        data = super().clean()
        # Items added in bulk wait, hidden, at KSh 1 until someone types the real price.
        if data.get('status') == 'available' and data.get('price') is not None and data['price'] <= 1:
            self.add_error('price', 'Type the real price before showing this item to customers.')
        external = data.get('ownership') != 'business-owned'
        if external and data.get('status') == 'available' and not self.instance.listing_active:
            # Straight into the normal queue instead of quietly going nowhere.
            data['status'] = 'pending'
        return data

    def save(self, *args, **kwargs):
        if self.instance.status != 'pending':           # staff chose this price, so nothing to review
            self.instance.approved_price = self.instance.price
        return super().save(*args, **kwargs)


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ('name', 'parent', 'description', 'position')
        widgets = {'description': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only one level: a type sits inside a main category, never inside another type.
        mains = Category.objects.filter(parent=None)
        if self.instance.pk:
            mains = mains.exclude(pk=self.instance.pk)
        self.fields['parent'].queryset = mains
        self.fields['parent'].empty_label = 'Nothing (main category)'

    def clean_parent(self):
        parent = self.cleaned_data.get('parent')
        if parent and self.instance.pk and self.instance.children.exists():
            raise forms.ValidationError('This category has its own types inside it, so it must stay a main category.')
        return parent


class ShopSettingsForm(forms.ModelForm):
    whatsapp_number = PhoneField(label='WhatsApp number', max_length=20)

    class Meta:
        model = ShopSettings
        fields = '__all__'


class SaleForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(status='available').order_by('name'))
    quantity = forms.IntegerField(min_value=1, initial=1)
    unit_price = forms.DecimalField(label='Price each (KSh)', min_value=1, max_digits=10, decimal_places=2)
    customer_name = forms.CharField(max_length=150, required=False)
    customer_phone = PhoneField(max_length=20, required=False)
    money = forms.ChoiceField(
        label='Who received the money?', required=False,
        choices=[('', 'Usual (consignment: Mjomba, online: the seller)'),
                 ('mjomba', 'Mjomba'), ('seller', 'The seller')])


class OrderPaymentForm(forms.Form):
    kind = forms.ChoiceField(label='What is it for?')
    amount = forms.DecimalField(
        label='Amount (KSh)', required=False, min_value=1, max_digits=10, decimal_places=2,
        help_text='Leave empty to take everything that is left to pay after delivery.')
    agreed = forms.BooleanField(label='The deposit amount was agreed with the customer', required=False)
    receipt = forms.CharField(
        label='M-Pesa code, if they paid by Till or Send Money', max_length=15, required=False)
    cash = forms.BooleanField(label='They paid in cash', required=False)

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['kind'].choices = [('delivery', 'Payment after delivery')]
        if order.has_custom_item and not order.paid:
            self.fields['kind'].choices += [('deposit', 'Deposit for a custom design')]
        else:
            del self.fields['agreed']

    def clean(self):
        return {'agreed': False, **super().clean()}
