// Get the existing cart from browser storage.
function getCart() {
    try {
        return JSON.parse(localStorage.getItem('mjombaCart')) || [];
    } catch (error) {
        console.error('Could not read cart:', error);
        return [];
    }
}

// Save the cart.
function saveCart(cart) {
    localStorage.setItem('mjombaCart', JSON.stringify(cart));
}

// Update the cart number displayed in the navigation.
function updateCartCount() {
    const cart = getCart();

    const totalItems = cart.reduce(
        (total, item) => total + Number(item.quantity || 1),
        0
    );

    document.querySelectorAll('.cart-count').forEach(element => {
        element.textContent = totalItems;
    });
}

// Add a product to the cart.
function addToCart(product, quantity = 1) {
    const cart = getCart();

    // Compare IDs as strings to avoid duplicate entries.
    const existingProduct = cart.find(
        item => String(item.id) === String(product.id)
    );

    if (existingProduct) {
        existingProduct.quantity =
            Number(existingProduct.quantity || 1) + quantity;
    } else {
        cart.push({
            ...product,
            id: String(product.id),
            quantity: quantity
        });
    }

    saveCart(cart);
    updateCartCount();

    alert(product.name + ' added to your cart!');
}

// Handle Add to Cart buttons on the homepage.
document.addEventListener('click', function(event) {
    const button = event.target.closest('.add-cart-button');

    if (!button) return;

    // Stop the product card link from opening.
    event.preventDefault();
    event.stopPropagation();

    const product = {
        id: button.dataset.productId,
        name: button.dataset.productName,
        price: button.dataset.productPrice,
        image: button.dataset.productImage,
        url: button.dataset.productUrl
    };

    addToCart(product);
});

// Display the saved cart count when the page loads.
updateCartCount();
