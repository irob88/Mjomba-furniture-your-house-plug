
from django.shortcuts import render, get_object_or_404
from .models import Product, Category


def home(request):

    # Get all available products
    products = Product.objects.filter(
        status='available'
    ).order_by('-date_added')

    # Get products selected as popular
    popular_products = Product.objects.filter(
        status='available',
        is_popular=True
    ).order_by('-date_added')

    # Get the latest products
    new_arrivals = Product.objects.filter(
        status='available'
    ).order_by('-date_added')[:8]

    # Get all furniture categories
    categories = Category.objects.all()

    context = {
        'products': products,
        'popular_products': popular_products,
        'new_arrivals': new_arrivals,
        'categories': categories,
    }

    return render(request, 'store/home.html', context)


def product_detail(request, slug):

    # Find the product using its unique slug
    product = get_object_or_404(
        Product,
        slug=slug,
        status='available'
    )

    # Prepare product information for the shopping cart
    product_data = {
        'id': product.id,
        'name': product.name,
        'slug': product.slug,
        'price': str(product.price),
        'condition': product.get_condition_display(),
        'ownership': product.get_ownership_display(),
        'location': product.location,
        'url': request.build_absolute_uri(),
        'image': product.image.url if product.image else '',
    }

    context = {
        'product': product,
        'product_data': product_data,
    }

    return render(
        request,
        'store/product_detail.html',
        context
    )
def cart(request):
    return render(request, 'store/cart.html')
